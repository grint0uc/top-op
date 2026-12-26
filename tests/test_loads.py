"""Remote force / moment / area / bearing loads: core/loads.py, the assembler, build and MCP."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import scipy.sparse as sp
import scipy.sparse.linalg as sla
import trimesh

from topop.core import loads
from topop.core.fem import Assembler
from topop.core.problem import Grid, Load, Material, Problem, Support
from topop.core.selection import compute_facets
from topop.core.voxelize import load_mesh
from topop.server.build import ProblemInvalid, build_problem, load_project_meshes
from topop.server.schemas import (
    FacetSelection,
    GridSpec,
    LoadSpec,
    MeshRef,
    PlaneSelection,
    PrimitiveSelection,
    ProjectIn,
    SupportSpec,
)


def _moment_about(xyz: np.ndarray, f: np.ndarray, c: np.ndarray) -> np.ndarray:
    return np.cross(xyz - c, f).sum(axis=0)


# ---- nodal_forces -------------------------------------------------------------------------------


@pytest.mark.parametrize("with_point", [False, True])
def test_nodal_forces_carry_the_total_force_and_moment_exactly(with_point: bool):
    rng = np.random.default_rng(3)
    xyz = rng.normal(size=(40, 3)) * [30.0, 5.0, 2.0] + [100.0, -20.0, 7.0]
    w = rng.random(40)
    F = np.array([12.0, -3.0, 40.0])
    M = np.array([150.0, 20.0, -75.0])
    P = np.array([-40.0, 0.0, 1190.0]) if with_point else None
    f = loads.nodal_forces(xyz, F, M, P, w)
    c = (w / w.sum()) @ xyz
    m_total = M + (np.cross(P - c, F) if with_point else 0.0)
    assert np.allclose(f.sum(axis=0), F, rtol=0, atol=1e-9 * np.abs(F).max())
    scale = np.abs(m_total).max()
    assert np.allclose(_moment_about(xyz, f, c), m_total, rtol=0, atol=1e-9 * scale)
    # the same resultant about any other point: a remote load is statically equivalent
    if with_point:
        assert np.allclose(_moment_about(xyz, f, P), M, rtol=0, atol=1e-9 * scale)


def test_nodal_forces_zero_weight_nodes_carry_nothing():
    xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [5, 5, 5]], dtype=float)
    f = loads.nodal_forces(xyz, [1.0, 0, 0], [0, 0, 2.0], None, np.array([1.0, 1.0, 1.0, 0.0]))
    assert np.all(f[3] == 0)
    assert np.allclose(f.sum(0), [1, 0, 0])


def test_plain_load_is_the_equal_split():
    xyz = np.arange(12, dtype=float).reshape(4, 3)
    f = loads.nodal_forces(xyz, [0.3, -1.0, 0.2])
    assert np.array_equal(f, np.tile(np.array([0.3, -1.0, 0.2]) / 4, (4, 1)))


def test_collinear_nodes_carry_moments_except_about_their_line():
    xyz = np.outer(np.arange(6.0), [0.0, 0.0, 2.0])  # a line along z
    f = loads.nodal_forces(xyz, [1.0, 0, 0], [0.0, 3.0, 0.0])
    c = xyz.mean(0)
    assert np.allclose(_moment_about(xyz, f, c), [0, 3, 0], atol=1e-12)
    with pytest.raises(ValueError, match="one line"):
        loads.nodal_forces(xyz, [1.0, 0, 0], [0.0, 0.0, 3.0])
    # a remote point on the line of action adds no moment, so that is fine too
    loads.nodal_forces(xyz, [0, 0, 1.0], None, [0.0, 0.0, 50.0])


def test_single_node_cannot_carry_a_moment():
    one = np.array([[1.0, 2.0, 3.0]])
    with pytest.raises(ValueError, match="single point"):
        loads.nodal_forces(one, [0, 0, 1.0], [1.0, 0, 0])
    with pytest.raises(ValueError, match="single point"):
        loads.nodal_forces(one, [0, 0, 1.0], None, [10.0, 2.0, 3.0])  # lever arm x force != 0
    assert np.allclose(loads.nodal_forces(one, [0, 0, 1.0], None, [1.0, 2.0, 30.0]), [[0, 0, 1]])


def test_bad_weights_are_refused():
    xyz = np.zeros((3, 3))
    for w, msg in [([1.0, 2.0], "3 nodes"), ([1.0, -1.0, 1.0], ">= 0"), ([0.0, 0.0, 0.0], "zero")]:
        with pytest.raises(ValueError, match=msg):
            loads.nodal_forces(xyz, [1.0, 0, 0], None, None, np.array(w))


# ---- assembler ----------------------------------------------------------------------------------


def _beam(shape=(24, 4, 4)) -> tuple[Problem, np.ndarray, np.ndarray]:
    grid = Grid(origin=(0.0, 0.0, 0.0), h=1.0, shape=shape)
    p = Problem(grid, np.ones(shape, bool), np.zeros(shape, np.int8), Material(nu=0.3))
    ids = np.arange(grid.n_nodes)
    ix, iy, iz = np.unravel_index(ids, grid.node_shape)
    p.supports = [Support(ids[ix == 0])]
    return p, ids, (ix, iy, iz)


def _compliance(p: Problem) -> tuple[float, Assembler]:
    asm = Assembler(p)
    K = asm.assemble(np.ones(asm.n_elements))
    u = sla.spsolve(sp.csc_matrix(K), asm.F_free[:, 0])
    return float(asm.F_free[:, 0] @ u), asm


def test_assembler_applies_moment_and_remote_point():
    p, ids, (ix, _, _) = _beam()
    tip = ids[ix == 24]
    xyz = loads.node_xyz(p.grid, tip)
    c = xyz.mean(0)
    P = c + np.array([30.0, 0.0, 0.0])  # 30 beyond the tip, on the beam axis
    F = np.array([0.0, 0.0, -2.0])
    p.loads = [Load(tip, tuple(F), point=tuple(P))]
    asm = Assembler(p)
    f = asm.F[:, 0].reshape(-1, 3)[asm.node_map[tip]]
    assert np.allclose(f.sum(0), F, atol=1e-12)
    assert np.allclose(_moment_about(xyz, f, c), np.cross(P - c, F), atol=1e-12)
    # identical to the explicit force + moment about the centroid
    p.loads = [Load(tip, tuple(F), moment=tuple(np.cross(P - c, F)))]
    assert np.allclose(Assembler(p).F, asm.F, atol=1e-15)


def test_cantilever_tip_moment_as_couple_and_as_moment_agree():
    p, ids, (ix, _, iz) = _beam()
    P, d = 1.0, 4.0  # couple: +x on the top edge row, -x on the bottom edge row, arm 4
    top, bottom = ids[(ix == 24) & (iz == 4)], ids[(ix == 24) & (iz == 0)]
    p.loads = [Load(top, (P, 0.0, 0.0)), Load(bottom, (-P, 0.0, 0.0))]
    c_couple, _ = _compliance(p)
    p.loads = [Load(ids[ix == 24], (0.0, 0.0, 0.0), moment=(0.0, P * d, 0.0))]
    c_moment, _ = _compliance(p)
    assert c_moment == pytest.approx(c_couple, rel=0.04)
    # Euler-Bernoulli tip rotation energy M^2 L / (E I) for reference (shear-free, nu effects aside)
    E_I = 1.0 * 4 * 4**3 / 12
    assert c_moment == pytest.approx((P * d) ** 2 * 24 / E_I, rel=0.05)


def test_cantilever_remote_tip_force_equals_force_plus_moment():
    # a force acting at a point beyond the tip = the same force at the tip + its lever moment
    p, ids, (ix, _, _) = _beam()
    tip = ids[ix == 24]
    c = loads.node_xyz(p.grid, tip).mean(0)
    p.loads = [Load(tip, (0.0, 0.0, -1.0), point=(36.0, 2.0, 2.0))]
    c_remote, _ = _compliance(p)
    p.loads = [Load(tip, (0.0, 0.0, -1.0), moment=tuple(np.cross([36.0 - c[0], 0, 0], [0, 0, -1])))]
    c_explicit, _ = _compliance(p)
    p.loads = [Load(tip, (0.0, 0.0, -1.0))]
    c_tip, _ = _compliance(p)
    assert c_remote == pytest.approx(c_explicit, rel=1e-12)
    assert c_remote > 3 * c_tip  # the 12-long lever more than doubles the tip deflection


# ---- weights ------------------------------------------------------------------------------------


def test_area_weights_are_tributary_areas_of_a_flat_face():
    shape, h = (6, 4, 3), 0.5
    grid = Grid(origin=(0.0, 0.0, 0.0), h=h, shape=shape)
    active = np.ones(shape, bool)
    ids = np.arange(grid.n_nodes)
    ix, iy, iz = np.unravel_index(ids, grid.node_shape)
    top = ids[iz == 3]
    w = loads.area_weights(grid, active, top)
    a = h * h
    edge_x, edge_y = np.isin(ix[top], [0, 6]), np.isin(iy[top], [0, 4])
    expect = np.where(edge_x & edge_y, a / 4, np.where(edge_x | edge_y, a / 2, a))
    assert np.allclose(w, expect)
    assert w.sum() == pytest.approx(6 * 4 * a)


def test_area_weights_inner_holes_and_lines():
    shape = (5, 5, 2)
    grid = Grid(origin=(0.0, 0.0, 0.0), h=1.0, shape=shape)
    active = np.ones(shape, bool)
    active[2, 2, :] = False  # a square through hole: its wall is exposed too
    ids = np.arange(grid.n_nodes)
    ix, iy, iz = np.unravel_index(ids, grid.node_shape)
    wall = ids[np.isin(ix, [2, 3]) & np.isin(iy, [2, 3])]  # the 4 wall edges, 3 nodes high
    w = loads.area_weights(grid, active, wall)
    assert w.sum() == pytest.approx(4 * 2 * 1.0)  # 4 walls of 1 x 2
    line = ids[(iy == 0) & (iz == 2)]  # one row along x: no face has all 4 corners selected
    assert np.all(loads.area_weights(grid, active, line) > 0)


def test_bearing_weights_load_the_half_the_force_pushes_into():
    t = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    xyz = np.column_stack([5 * np.cos(t), 5 * np.sin(t), np.zeros_like(t)])
    axis = loads.HoleAxis(point=np.zeros(3), direction=np.array([0, 0, 1.0]), radius=5.0)
    w = loads.bearing_weights(xyz, [10.0, 0.0, 0.0], [axis])
    assert np.allclose(w, np.maximum(0, np.cos(t)))
    with pytest.raises(ValueError, match="non-zero force"):
        loads.bearing_weights(xyz, [0.0, 0.0, 0.0], [axis])
    with pytest.raises(ValueError, match="parallel to the hole axis"):
        loads.bearing_weights(xyz, [0.0, 0.0, 3.0], [axis])


def test_bearing_refuses_an_axial_force_despite_axis_rounding_noise():
    # a fitted axis is never exactly the force direction: [0, -1, -1.4e-16] for a y bore
    t = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    ring = np.column_stack([26 * np.cos(t), np.zeros_like(t), 26 * np.sin(t)])
    xyz = np.concatenate([ring + [0.0, y, 0.0] for y in (-30.0, 0.0, 30.0)])
    d = np.array([0.0, -1.0, -1.3793113e-16])
    axis = loads.HoleAxis(point=np.zeros(3), direction=d / np.linalg.norm(d), radius=26.0)
    with pytest.raises(ValueError, match="parallel to the hole axis"):
        loads.bearing_weights(xyz, [0.0, 100.0, 0.0], [axis])
    w = loads.bearing_weights(xyz, [0.0, 100.0, 1.0], [axis])  # slightly off-axis: still a pin
    assert np.allclose(w / w.max(), np.maximum(0, np.tile(np.sin(t), 3)), atol=1e-9)


def _tube(r_in=5.0, r_out=10.0, height=10.0, at=(0.0, 0.0, 0.0)) -> trimesh.Trimesh:
    m = trimesh.creation.annulus(r_min=r_in, r_max=r_out, height=height, sections=64)
    m.apply_translation(at)
    return m


def test_hole_axes_fit_each_bore():
    mesh = trimesh.util.concatenate([_tube(), _tube(r_in=3.0, at=(40.0, 0.0, 0.0))])
    inner = np.flatnonzero(
        np.einsum(
            "ij,ij->i",
            mesh.face_normals[:, :2],
            mesh.triangles_center[:, :2]
            - np.where(mesh.triangles_center[:, :1] > 20, [[40.0, 0.0]], [[0.0, 0.0]]),
        )
        < -0.5
    )
    axes = sorted(loads.hole_axes(mesh, inner), key=lambda a: a.point[0])
    assert len(axes) == 2
    for ax, x0, r in zip(axes, (0.0, 40.0), (5.0, 3.0), strict=True):
        assert abs(abs(ax.direction[2]) - 1) < 1e-9
        assert np.allclose(ax.point[:2], [x0, 0.0], atol=1e-6)
        assert ax.radius == pytest.approx(r, rel=0.01)
    flat = np.flatnonzero(mesh.face_normals[:, 2] > 0.9)
    with pytest.raises(ValueError, match="not a cylinder"):
        loads.hole_axes(mesh, flat)


# ---- build (LoadSpec.distribution / moment / point) ---------------------------------------------


@pytest.fixture(scope="module")
def tube_path(tmp_path_factory) -> str:
    p = tmp_path_factory.mktemp("tube") / "tube.stl"
    _tube().export(p)
    return str(p)


def _bore_facet(path: str) -> int:
    facets, _ = compute_facets(load_mesh(path))
    return next(f["id"] for f in facets if f["kind"] == "cylinder" and f["radius"] < 7)


def _tube_project(path: str, load: LoadSpec) -> ProjectIn:
    base = SupportSpec(id="base", selection=PlaneSelection(point=[0, 0, -5], normal=[0, 0, 1]))
    return ProjectIn(
        name="tube",
        design_mesh=MeshRef(path=path),
        grid=GridSpec(elements_along_longest=20),
        supports=[base],
        loads=[load],
    )


def _built(project: ProjectIn):
    return build_problem(project, load_project_meshes(project, load_mesh))


@pytest.mark.parametrize("how", ["facets", "cylinder", "wide cylinder"])
def test_bearing_load_on_a_bore(tube_path: str, how: str):
    if how == "facets":
        sel = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    else:  # local Y -> world Z: rotate +90 deg about x; height 12 > the tube's 10, at the origin
        t = [1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1]
        radius = 6.5 if how == "cylinder" else 12.0  # 12: the whole tube, outer wall included
        sel = PrimitiveSelection(kind="cylinder", transform=t, size=[radius, 12.0, 1.0])
    F = [1000.0, 0.0, 0.0]
    built = _built(
        _tube_project(tube_path, LoadSpec(id="pin", selection=sel, force=F, distribution="bearing"))
    )
    ld = built.problem.loads[0]
    xyz = loads.node_xyz(built.grid, ld.nodes)
    assert ld.weights is not None and ld.weights.shape == (ld.nodes.size,)
    h = built.grid.h
    wall = np.linalg.norm(xyz[:, :2], axis=1) <= 5.0 + 1.5 * h
    loaded = ld.weights > 0
    # only the bore wall: end faces and the outer wall inside the selection carry nothing
    assert not (loaded & ~wall).any()
    inner = wall & (np.abs(xyz[:, 2]) < 5.0 - h / 2)  # the wall away from the end faces
    assert 0.25 < loaded[inner].mean() < 0.75  # the +x half of the bore only
    assert (xyz[loaded, 0] > -h).all() and (xyz[inner & ~loaded, 0] < h).all()
    f = loads.load_nodal_forces(ld, xyz)
    assert np.allclose(f.sum(0), F)
    # cosine weighting: nodes facing +x carry more than those at the side of the bore
    front = loaded & (xyz[:, 0] > 4)
    side = loaded & (np.abs(xyz[:, 1]) > 4)
    assert ld.weights[front].mean() > 2 * ld.weights[side].mean()
    # the same force per unit length of bore (away from its ends)
    layer = np.round(xyz[:, 2] / h).astype(int)
    fx = np.array([f[layer == k, 0].sum() for k in range(-3, 4)])
    assert np.allclose(fx, fx.mean(), rtol=0.05)


def test_bearing_on_a_tilted_tessellated_bore_refuses_an_axial_force(tmp_path: Path):
    tube = _tube()
    rot = trimesh.transformations.rotation_matrix(np.radians(37.0), [1.0, 0.3, 0.0])
    tube.apply_transform(rot)
    path = tmp_path / "tilted.stl"
    tube.export(path)
    bore = FacetSelection(mesh_id=str(path), facet_ids=[_bore_facet(str(path))])
    axial = (rot[:3, :3] @ [0.0, 0.0, 1000.0]).tolist()
    spec = LoadSpec(id="pin", selection=bore, force=axial, distribution="bearing")
    project = _tube_project(str(path), spec)
    z0 = float(tube.bounds[0, 2]) + 3.0
    project.supports[0].selection = PlaneSelection(point=[0, 0, z0], normal=[0, 0, 1])
    with pytest.raises(ProblemInvalid) as err:
        _built(project)
    (issue,) = err.value.issues
    assert "parallel to the hole axis" in issue


def test_area_load_and_remote_moment_are_built(tube_path: str):
    top = PlaneSelection(point=[0, 0, 5], normal=[0, 0, 1])
    spec = LoadSpec(
        id="p",
        selection=top,
        force=[0, 0, -10.0],
        distribution="area",
        moment=[0.0, 0.0, 50.0],
        point=[0.0, 0.0, 100.0],
    )
    ld = _built(_tube_project(tube_path, spec)).problem.loads[0]
    assert ld.weights is not None and ld.weights.max() > ld.weights.min() > 0
    assert ld.moment == (0.0, 0.0, 50.0) and ld.point == (0.0, 0.0, 100.0)
    plain = _built(_tube_project(tube_path, LoadSpec(id="p", selection=top, force=[0, 0, -1.0])))
    assert plain.problem.loads[0].weights is None  # uniform: equal split, as before


def test_remote_load_resultant_does_not_depend_on_the_resolution(tube_path: str):
    # the hand-built couples moved with h; a remote load is re-spread exactly on every grid
    bore = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    F, P = np.array([0.0, 3.5, 0.0]), np.array([0.0, 0.0, 1140.0])
    spec = LoadSpec(id="pole", selection=bore, force=F.tolist(), point=P.tolist())
    for eal in (12, 20, 28):
        project = _tube_project(tube_path, spec)
        project.grid.elements_along_longest = eal
        built = _built(project)
        ld = built.problem.loads[0]
        xyz = loads.node_xyz(built.grid, ld.nodes)
        f = loads.load_nodal_forces(ld, xyz)
        assert np.allclose(f.sum(0), F, atol=1e-9)
        assert np.allclose(_moment_about(xyz, f, P), 0.0, atol=1e-9 * 3.5 * 1140)


def test_impossible_loads_are_refused_with_a_reason(tube_path: str):
    top = PlaneSelection(point=[0, 0, 5], normal=[0, 0, 1])
    bore = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    cases = [
        (
            LoadSpec(id="a", selection=top, force=[1.0, 0, 0], distribution="bearing"),
            "not a plane selection",
        ),
        (
            LoadSpec(id="b", selection=bore, force=[0, 0, 1.0], distribution="bearing"),
            "parallel to the hole axis",
        ),
        (
            LoadSpec(
                id="c", selection=bore, force=[0, 0, 0], moment=[1.0, 0, 0], distribution="bearing"
            ),
            "non-zero force",
        ),
    ]
    for spec, msg in cases:
        with pytest.raises(ProblemInvalid, match=msg):
            _built(_tube_project(tube_path, spec))


# ---- MCP + entities -----------------------------------------------------------------------------


def test_mcp_add_load_takes_moment_point_and_distribution(
    examples_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import anyio
    from mcp import Client

    from tests.test_mcp import Agent
    from topop.mcp_server import create_server

    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path / "data"))

    async def scenario():
        async with Client(create_server()) as client:
            agent = Agent(client)
            tools = {t.name: t for t in (await client.list_tools()).tools}
            props = tools["add_load"].input_schema["properties"]
            assert {"moment", "point", "distribution"} <= set(props)
            assert "bearing" in tools["add_load"].description
            mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
            pid = (
                await agent(
                    "create_project", name="c", design_mesh_id=mesh["id"], elements_along_longest=16
                )
            )["project_id"]
            await agent(
                "add_support",
                project_id=pid,
                selection={"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]},
            )
            out = await agent(
                "add_load",
                project_id=pid,
                force=[0, 0, -1],
                point=[100, 10, 10],
                moment=[0, 0, 2],
                distribution="area",
                selection={"kind": "plane", "point": [60, 0, 0], "normal": [1, 0, 0]},
            )
            assert out["load"]["point"] == [100, 10, 10]
            assert out["load"]["moment"] == [0, 0, 2]
            assert out["load"]["distribution"] == "area"
            assert "error" not in out
            # the moment the part gets at the centroid, the lever of `point` included
            app = out["applied"]
            c = np.asarray(app["centroid"])
            want = np.array([0, 0, 2.0]) + np.cross(np.array([100, 10, 10.0]) - c, [0, 0, -1.0])
            assert np.allclose(app["moment_at_centroid"], want, rtol=1e-5)
            assert app["n_loaded"] == out["resolved"]["count"]
            stats = await agent("voxel_stats", project_id=pid)
            (bl,) = stats["boundaries"]["loads"]
            assert bl["point"] == [100, 10, 10] and bl["moment"] == [0, 0, 2]
            assert bl["distribution"] == "area"
            assert np.allclose(bl["moment_at_centroid"], want, rtol=1e-5)
            ents = await agent("list_entities", project_id=pid)
            bad = await agent(
                "add_load",
                project_id=pid,
                force=[1, 0, 0],
                distribution="bearing",
                selection={"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]},
            )
            assert bad["label"] == "L2" and bad["resolved"]["count"] > 0
            assert "bearing distribution needs the hole's surface" in bad["error"]
            assert "run refuses it" in bad["error"]
            return ents

    from topop.entities import entity_line

    ents = anyio.run(scenario)
    (row,) = ents["loads"]
    assert row["moment"] == [0, 0, 2] and row["point"] == [100, 10, 10]
    line = entity_line(row)
    assert line.startswith("L1 force (0, 0, -1) moment (0, 0, 2) acting at (100, 10, 10) = ")
    assert "moment_at_centroid" in row and " + moment (" in line
    assert ", area distribution (case 0" in line


def test_bearing_load_rows_show_the_loaded_half(tube_path: str, tmp_path: Path):
    from topop.agent import Session
    from topop.entities import build_entities, entity_line

    s = Session(tmp_path / "d")
    bore = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    spec = LoadSpec(id="a", selection=bore, force=[100.0, 0, 0], distribution="bearing")
    project = _tube_project(tube_path, spec)
    project.loads.append(spec.model_copy(update={"id": "b", "force": [-100.0, 0, 0]}))
    pid = s.create_project(project).id
    model = build_entities(s.store, pid)
    plus, minus = model.loads
    for row, sign in ((plus, 1), (minus, -1)):
        assert 0 < row["n_loaded"] < row["n_nodes"]
        # drawn on the wall the pin pushes into, not on the far side of the bore
        assert all(sign * a[0] > 2.0 for a in row["anchors"]), row["anchors"]
        assert sign * row["loaded_bbox"][0 if sign > 0 else 1][0] > -1.0
        assert f"{row['n_loaded']} of {row['n_nodes']} nodes loaded" in entity_line(row)
    rows = s.boundaries(pid)["loads"]
    assert rows[0]["distribution"] == "bearing" and rows[0]["n_loaded"] == plus["n_loaded"]


def test_bearing_force_along_the_axis_is_flagged(tube_path: str, tmp_path: Path):
    from topop.agent import Session

    s = Session(tmp_path / "d")
    bore = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    spec = LoadSpec(id="pin", selection=bore, force=[1.5, 0, -5.0], distribution="bearing")
    pid = s.create_project(_tube_project(tube_path, spec)).id
    ld = s.get_project(pid).loads[0]
    applied = s.load_applied(pid, ld.id)
    assert applied["axial_share"] == pytest.approx(5.0 / np.hypot(1.5, 5.0), rel=1e-3)
    (w,) = applied["warnings"]
    assert w.startswith("L1: 96 % of the force is along the hole axis") and "split it" in w
    assert any("along the hole axis" in x for x in s.voxel_stats(pid).warnings)
    radial = spec.model_copy(update={"force": [5.0, 0, -1.0]})
    pid2 = s.create_project(_tube_project(tube_path, radial)).id
    assert "warnings" not in s.load_applied(pid2, "pin")


def test_a_moment_on_a_bore_reports_the_share_carried_by_axial_shear(tube_path: str, tmp_path):
    from topop.agent import Session

    s = Session(tmp_path / "d")
    bore = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    tilt = LoadSpec(id="m", selection=bore, force=[0, 0, 0], moment=[1000.0, 0, 0])
    pid = s.create_project(_tube_project(tube_path, tilt)).id
    applied = s.load_applied(pid, "m")
    assert 0.3 < applied["moment_axial_share"] < 0.9
    assert any("of the moment is carried by shear along the bore" in w for w in applied["warnings"])
    assert any("carried by shear along the bore" in w for w in s.voxel_stats(pid).warnings)
    twist = tilt.model_copy(update={"moment": [0, 0, 1000.0]})  # about the axis: no axial shear
    pid2 = s.create_project(_tube_project(tube_path, twist)).id
    assert s.load_applied(pid2, "m")["moment_axial_share"] == pytest.approx(0.0, abs=1e-9)
    assert "warnings" not in s.load_applied(pid2, "m")


def test_bearing_without_a_point_acts_on_the_hole_axis(tube_path: str):
    # the loaded half-bore's voxel asymmetry moved the resultant off the pin: a spurious moment
    bore = FacetSelection(mesh_id=tube_path, facet_ids=[_bore_facet(tube_path)])
    F = [70.0, 40.0, 0.0]  # not along a grid axis
    spec = LoadSpec(id="pin", selection=bore, force=F, distribution="bearing")
    built = _built(_tube_project(tube_path, spec))
    ld = built.problem.loads[0]
    assert ld.point is not None and np.allclose(ld.point[:2], [0.0, 0.0], atol=1e-6)
    xyz = loads.node_xyz(built.grid, ld.nodes)
    f = loads.load_nodal_forces(ld, xyz)
    assert np.allclose(f.sum(0), F)
    m = _moment_about(xyz, f, np.asarray(ld.point))
    assert np.allclose(m, 0.0, atol=1e-9 * 80 * 10)
    explicit = _built(_tube_project(tube_path, spec.model_copy(update={"point": list(ld.point)})))
    assert np.allclose(loads.load_nodal_forces(explicit.problem.loads[0], xyz), f)
