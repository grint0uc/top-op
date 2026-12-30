"""Will it hold: material presets, displacement, safety factor, the thresholded part's compliance,
stress-limit misses and filter-radius guards."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import anyio
import numpy as np
import pytest
from mcp import Client

from topop import materials
from topop.agent import Session
from topop.core import benchmarks
from topop.core.optimize import optimize
from topop.mcp_server import create_server
from topop.server.schemas import ProjectIn

SUPPORT = {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}
TIP = {"kind": "normal", "direction": [0, 0, 1], "within": [[48, -4, 16], [64, 24, 24]]}


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(d))
    return d


def tip_cantilever():
    # 4 layers: with 2, a symmetric pair of cells ends at rho 0.4995 / 0.5005, and the 0.5 cut
    # (5.6x stiffer or softer) then depends on the CPU's rounding
    pb = benchmarks.cantilever(30, 10, 4)
    pb.passive[-2:, :2, :] = 1  # material under the tip load at any threshold
    return pb


# ---- core: end-of-run numbers -------------------------------------------------------------------


def test_solid_compliance_matches_a_crisp_run_and_undercuts_a_grey_one():
    pb = tip_cantilever()
    base = benchmarks.cantilever_params()
    grey = optimize(pb, dataclasses.replace(base, max_iter=60))
    assert grey.grey_fraction > 0.3
    # the penalised grey field reads far less stiff than the part that is exported
    assert grey.solid_compliance < 0.7 * grey.compliance
    assert grey.compliance == pytest.approx(grey.history[-1].compliance, rel=0.01)
    crisp = optimize(pb, dataclasses.replace(base, max_iter=100, heaviside=True))
    assert crisp.grey_fraction < 0.15
    free = pb.passive == 0
    assert np.abs(np.asarray(crisp.rho)[free] - 0.5).min() > 0.05  # no cell on the cut's edge
    assert crisp.solid_compliance == pytest.approx(crisp.compliance, rel=0.1)
    assert crisp.solid_case_compliance == pytest.approx((crisp.solid_compliance,))
    assert not crisp.solid_broken


def test_max_displacement_scales_with_one_over_E_and_bounds_the_mean_tip_deflection():
    pb = benchmarks.tip_loaded_beam(16, 4, 4)
    params = dataclasses.replace(benchmarks.cantilever_params(), max_iter=1, volfrac=0.9)
    r1 = optimize(pb, params)
    pb.material = dataclasses.replace(pb.material, E=2000.0)
    r2 = optimize(pb, params)
    # |F| = 1 spread evenly over the tip: compliance = mean tip deflection <= max |u|
    assert r1.compliance <= r1.max_displacement < 1.5 * r1.compliance
    assert r2.max_displacement == pytest.approx(r1.max_displacement / 2000.0, rel=1e-3)
    assert r2.solid_max_displacement == pytest.approx(r1.solid_max_displacement / 2000, rel=1e-3)
    assert np.allclose(r1.stress, r2.stress, rtol=1e-3, atol=1e-9)  # stress does not see E


def test_solid_compliance_is_dropped_when_the_cut_loses_the_load():
    pb = benchmarks.cantilever(30, 10, 2)  # the tip edge load ends up on void at 0.5
    params = dataclasses.replace(benchmarks.cantilever_params(), max_iter=80, heaviside=True)
    r = optimize(pb, params)
    assert r.solid_broken and r.solid_compliance is None and r.compliance > 0


def test_solid_cut_of_a_float32_iterative_run_is_never_a_bogus_number(monkeypatch):
    # 5 iterations: the cut has a floating piece; float32 cannot hold its Emin / E contrast
    pb = benchmarks.cantilever(12, 6, 2)
    base = dataclasses.replace(benchmarks.cantilever_params(), max_iter=5)
    ref = optimize(pb, dataclasses.replace(base, solver="direct"))
    assert ref.solid_broken and ref.solid_compliance is None
    r = optimize(pb, dataclasses.replace(base, solver="amg", dtype="float32"))
    assert r.solid_broken and r.solid_compliance is None  # was 0.56 against a grey 301
    # above DIRECT_MAX_DOFS the run's own solver must reach its tolerance, else no number
    monkeypatch.setattr("topop.core.optimize.DIRECT_MAX_DOFS", 0)
    with pytest.warns(UserWarning):  # the solver's own CG breakdown notes
        r = optimize(pb, dataclasses.replace(base, solver="amg", dtype="float32"))
    assert r.solid_unconverged and r.solid_compliance is None and not r.solid_broken
    assert r.compliance > 0


# ---- materials ----------------------------------------------------------------------------------


def test_presets_and_verdicts():
    assert materials.preset("petg") == ("PETG", materials.PRESETS["PETG"])
    assert materials.preset("Custom") == ("custom", None)
    with pytest.raises(ValueError, match="valid"):
        materials.preset("unobtainium")
    sf, text = materials.verdict(50.0, 10.0)
    assert sf == 5.0 and text.startswith("holds")
    assert materials.verdict(50.0, 40.0)[1].startswith("marginal")
    assert "does NOT hold" in materials.verdict(50.0, 100.0)[1]
    assert materials.resolve(None, 1.0, 0.3)["name"] == "not set"
    assert materials.resolve(None, 2000.0, 0.3)["name"] == "custom"
    stored = {"name": "PLA", "E": 3500.0, "nu": 0.36, "yield": 50.0}
    assert materials.resolve(stored, 3500.0, 0.36)["yield"] == 50.0
    assert "yield" not in materials.resolve(stored, 3000.0, 0.36)  # E changed since
    # a custom E / yield is in the user's units: no "N, mm, MPa" label
    custom = {"name": "custom", "E": 70.0, "nu": 0.3, "yield": 0.3}
    assert "units" not in materials.resolve(custom, 70.0, 0.3)
    assert materials.resolve(stored, 3500.0, 0.36)["units"] == "N, mm, MPa"
    # the printed number never contradicts the verdict's threshold
    assert "safety factor 1.99 (< 2)" in materials.verdict(1.996, 1.0)[1]
    assert materials.verdict(2.0, 1.0)[1] == "holds: safety factor 2 against yield"
    assert "peak stress is 1.01 x yield" in materials.verdict(0.999, 1.0)[1]
    assert "peak stress is 1.04 x yield" in materials.verdict(0.96, 1.0)[1]
    # a run that already has a stress limit is not told to add one
    assert "a stress_limit" in materials.verdict(50.0, 40.0)[1]
    assert "a lower stress_limit" in materials.verdict(50.0, 40.0, has_limit=True)[1]
    assert "lower the stress_limit" in materials.verdict(50.0, 100.0, has_limit=True)[1]
    # a peak at a support is quoted next to the factor of the free design
    sf, text = materials.verdict(50.0, 1.892, at_bc=(2.42, "support"))
    assert sf == pytest.approx(26.43, abs=0.01)
    assert text == "holds: safety factor 26.4 against yield (20.7 at the support cells, left out)"
    assert "at the" not in materials.verdict(50.0, 1.892, at_bc=(1.0, "support"))[1]


def test_default_E_passed_explicitly_stays_not_set(examples_dir):
    s = Session()
    mesh = s.load_mesh(examples_dir / "cantilever.stl")
    pid = s.create_project(ProjectIn.model_validate({"design_mesh": {"mesh_id": mesh.id}})).id
    s.set_material(pid, E=1.0, nu=0.3)
    assert s.material(pid)["name"] == "not set"
    s.set_material(pid, nu=0.33)
    assert s.material(pid) == {"name": "not set", "E": 1.0, "nu": 0.33}
    s.set_material(pid, yield_strength=20.0)  # a yield means the user chose E = 1 units
    assert s.material(pid) == {"name": "custom", "E": 1.0, "nu": 0.33, "yield": 20.0}
    s.set_material(pid, E=1.0)
    assert s.material(pid)["name"] == "custom"


def test_min_feature_edit_is_all_or_nothing(examples_dir, monkeypatch):
    s = Session()
    mesh = s.load_mesh(examples_dir / "cantilever.stl")
    pid = s.create_project(ProjectIn.model_validate({"design_mesh": {"mesh_id": mesh.id}})).id
    s.set_grid(pid, elements_along_longest=30)
    s.set_params(pid, min_feature=12.0)
    before = s.get_project(pid)

    def boom(project_id):
        raise MemoryError("voxelization")

    monkeypatch.setattr(s, "_domain", boom)
    with pytest.raises(MemoryError):
        s.set_grid(pid, elements_along_longest=60)
    with pytest.raises(MemoryError):
        s.set_params(pid, min_feature=4.0)
    after = s.get_project(pid)
    assert after.grid == before.grid and after.params == before.params
    assert s.min_feature(pid) == 12.0


def test_rmin_below_one_and_a_half_warns():
    from topop.server.build import rmin_warning

    assert "barely filters" in rmin_warning(1.01)
    assert "no filter" in rmin_warning(1.0)
    assert rmin_warning(1.5) is None and rmin_warning(3.0) is None
    assert "too large" in rmin_warning(60.0) and "refused" in rmin_warning(60.0)


def test_session_material_presets_yield_and_min_feature(examples_dir):
    s = Session()
    mesh = s.load_mesh(examples_dir / "cantilever.stl")
    pid = s.create_project(ProjectIn.model_validate({"design_mesh": {"mesh_id": mesh.id}})).id
    assert s.material(pid)["name"] == "not set"
    p = s.set_material(pid, material="PETG")
    assert (p.material.E, p.material.nu) == (2100.0, 0.38)
    assert s.material(pid) == {
        "name": "PETG", "E": 2100.0, "nu": 0.38, "yield": 45.0, "units": "N, mm, MPa"
    }  # fmt: skip
    s.set_material(pid, yield_strength=40.0)
    assert s.material(pid)["yield"] == 40.0 and s.material(pid)["name"] == "PETG"
    s.set_material(pid, E=2000.0)
    assert s.material(pid)["name"] == "custom" and s.material(pid)["yield"] == 40.0
    with pytest.raises(ValueError, match="valid"):
        s.set_material(pid, material="wood")
    # rmin <= 1 is the identity filter
    with pytest.raises(ValueError, match="no filter"):
        s.set_params(pid, rmin=1.0)
    with pytest.raises(ValueError, match="too large: it is in voxels"):
        s.set_params(pid, rmin=60.0)
    # min_feature keeps the physical filter radius across resolutions (cantilever: 60 long)
    s.set_grid(pid, elements_along_longest=30)  # h = 2
    assert s.set_params(pid, min_feature=12.0).params.rmin == pytest.approx(3.0)
    assert s.set_grid(pid, elements_along_longest=60).params.rmin == pytest.approx(6.0)
    assert s.set_grid(pid, elements_along_longest=10).params.rmin == pytest.approx(1.5)  # floor
    assert s.set_params(pid, rmin=2.5).params.rmin == 2.5  # an explicit rmin drops min_feature
    assert s.min_feature(pid) is None
    assert s.set_grid(pid, elements_along_longest=30).params.rmin == 2.5
    with pytest.raises(ValueError, match="not both"):
        s.set_params(pid, rmin=2.0, min_feature=4.0)
    # a min_feature that needs rmin > 50 is refused where it is given, in mesh-unit terms, and
    # so is a finer grid that would push it there; both leave the project as it was
    before = s.get_project(pid)
    with pytest.raises(ValueError, match=r"min_feature 5000 is 1250 voxels .* at most 200"):
        s.set_params(pid, min_feature=5000.0)
    assert s.get_project(pid).params == before.params and s.min_feature(pid) is None
    s.set_params(pid, min_feature=150.0)  # h = 2: rmin 37.5
    with pytest.raises(ValueError, match="min_feature 150 is 75 voxels"):
        s.set_grid(pid, elements_along_longest=60)
    assert s.get_project(pid).grid.elements_along_longest == 30
    assert s.get_project(pid).params.rmin == pytest.approx(37.5)


def test_case_file_rmin_one_still_runs_but_warns(examples_dir):
    s = Session()
    mesh = s.load_mesh(examples_dir / "cantilever.stl")
    body = {"design_mesh": {"mesh_id": mesh.id}, "params": {"rmin": 1.0}}
    pid = s.create_project(ProjectIn.model_validate(body)).id  # an existing case file
    notes = [w for w in s.voxel_stats(pid).warnings if "rmin" in w]
    assert len(notes) == 1 and "rmin=1 is no filter" in notes[0]  # one rule, said once
    from topop.server.build import params_warnings  # run stats (build_problem) take the same

    assert [w for w in params_warnings(s.get_project(pid).params) if "rmin" in w] == notes
    s.set_params(pid, rmin=2.0)
    assert not any("no filter" in w for w in s.voxel_stats(pid).warnings)


# ---- MCP ----------------------------------------------------------------------------------------


class Agent:
    def __init__(self, client: Client):
        self.client = client

    async def __call__(self, tool: str, /, **args) -> dict:
        res = await self.client.call_tool(tool, args)
        assert not res.is_error, f"{tool} failed: {res.content[0].text}"
        return json.loads(res.content[0].text)

    async def fails(self, tool: str, /, **args) -> str:
        res = await self.client.call_tool(tool, args)
        assert res.is_error, f"{tool} should have failed"
        return res.content[0].text


def drive(scenario):
    async def main():
        async with Client(create_server()) as client:
            return await scenario(Agent(client))

    return anyio.run(main)


async def cantilever(agent: Agent, examples_dir: Path, **project) -> str:
    mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
    made = await agent(
        "create_project",
        name="cantilever",
        design_mesh_id=mesh["id"],
        **{"elements_along_longest": 16, "max_iter": 50, **project},
    )
    await agent("add_support", project_id=made["project_id"], selection=SUPPORT)
    await agent("add_load", project_id=made["project_id"], selection=TIP, force=[0, 0, -100])
    return made["project_id"]


def test_mcp_run_reports_strength_solid_compliance_and_displacement(examples_dir):
    async def scenario(agent: Agent):
        pid = await cantilever(agent, examples_dir, material="PLA")
        out = await agent("run", project_id=pid, max_iter=30)
        st = out["strength"]
        assert st["material"] == "PLA" and st["yield"] == 50.0
        assert st["safety_factor"] == pytest.approx(50.0 / st["peak_stress"], rel=1e-4)
        assert st["verdict"].split(":")[0] in ("holds", "marginal", "does NOT hold")
        assert st["max_displacement"] > 0 and st["solid_max_displacement"] > 0
        assert 0 < out["compliance"]["solid"] < out["compliance"]["last"]
        assert out["compliance"]["grey"] > out["compliance"]["solid"]
        assert out["grey_fraction"] > 0.15
        assert any("compare runs by compliance.solid" in w for w in out["warnings"])
        assert out["grid"]["min_member"] == pytest.approx(2 * 2.0 * out["grid"]["h"], rel=1e-4)
        ss = await agent("result_stress_summary", run_id=out["run_id"])
        assert ss["material"]["name"] == "PLA" and ss["verdict"] == st["verdict"]
        assert ss["safety_factor"] == pytest.approx(50.0 / ss["max_excluding_bc"], rel=1e-4)
        assert ss["solid_max_displacement"] > 0
        if ss["at_bc"] and ss["max"] > ss["max_excluding_bc"]:
            assert f"at the {ss['at_bc_kind']} cells, left out" in ss["verdict"]

        # stress does not depend on E: the same run with steel's E has the same peak, less sag
        await agent("set_material", project_id=pid, material="steel", nu=0.36)
        steel = (await agent("run", project_id=pid, max_iter=30))["strength"]
        assert steel["peak_stress"] == pytest.approx(st["peak_stress"], rel=1e-3)
        assert steel["max_displacement"] == pytest.approx(
            st["max_displacement"] * 3500 / 210000, rel=0.05
        )
        assert steel["safety_factor"] > st["safety_factor"]

        # no material: no verdict, a hint; displacements flagged as relative
        bare = await cantilever(agent, examples_dir)
        made = await agent("get_project", project_id=bare)
        assert made["material"]["E"] == 1.0
        bare_run = await agent("run", project_id=bare, max_iter=4)
        b = bare_run["strength"]
        assert b["material"] == "not set" and "safety_factor" not in b
        assert b["verdict"].startswith("unknown") and "relative" in b["displacement_note"]
        # a yield alone applies to the finished run (stress is independent of E)
        await agent("set_material", project_id=bare, yield_strength=1000.0)
        again = (await agent("get_run", run_id=bare_run["run_id"]))["strength"]
        assert again["material"] == "custom" and again["safety_factor"] == pytest.approx(
            1000.0 / b["peak_stress"], rel=1e-4
        )

    drive(scenario)


def test_mcp_material_and_rmin_validation(examples_dir):
    async def scenario(agent: Agent):
        mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
        bad = await agent.fails(
            "create_project", name="x", design_mesh_id=mesh["id"], material="balsa"
        )
        assert "valid" in bad
        custom = await agent.fails(
            "create_project", name="x", design_mesh_id=mesh["id"], material="custom"
        )
        assert "needs E" in custom
        assert "no filter" in await agent.fails(
            "create_project", name="x", design_mesh_id=mesh["id"], rmin=1.0
        )
        made = await agent(
            "create_project",
            name="x",
            design_mesh_id=mesh["id"],
            material="custom",
            E=1000.0,
            yield_strength=30.0,
        )
        assert made["material"] == {"name": "custom", "E": 1000.0, "nu": 0.3, "yield": 30.0}
        pid = made["project_id"]
        # a bad material is refused before anything is stored: no orphan projects
        n = len((await agent("list_projects"))["projects"])
        assert "nu" in await agent.fails(
            "create_project", name="x", design_mesh_id=mesh["id"], nu=0.7
        )
        assert "yield_strength" in await agent.fails(
            "create_project", name="x", design_mesh_id=mesh["id"], yield_strength=-5.0
        )
        assert len((await agent("list_projects"))["projects"]) == n
        # the old defaults passed explicitly are still no material
        dflt = await agent("create_project", name="d", design_mesh_id=mesh["id"], E=1.0, nu=0.3)
        assert dflt["material"]["name"] == "not set" and "units" not in dflt["material"]
        assert "no filter" in await agent.fails("set_params", project_id=pid, rmin=0.9)
        assert "barely filters" in (await agent("set_params", project_id=pid, rmin=1.2))["warning"]
        p = await agent("set_params", project_id=pid, min_feature=8.0)
        assert p["min_feature"] == 8.0 and p["params"]["rmin"] > 1.5 and "warning" not in p
        # the per-project state shows where an agent looks, and set_grid says what it rescaled
        got = await agent("get_project", project_id=pid)
        assert got["material"]["yield"] == 30.0 and got["min_feature"] == 8.0
        g = await agent("set_grid", project_id=pid, elements_along_longest=40)
        assert g["min_feature"] == 8.0 and g["rmin"] == pytest.approx(8.0 / (2 * 60 / 40), rel=1e-4)
        p = await agent("set_params", project_id=pid, min_feature=0)
        assert "min_feature" not in p
        assert "min_feature" not in await agent("get_project", project_id=pid)
        m = await agent("set_material", project_id=pid, material="Al6061")
        assert m["material"]["E"] == 68900.0 and m["material"]["yield"] == 276.0

    drive(scenario)


def test_mcp_warns_when_a_stress_limit_is_missed(examples_dir):
    async def scenario(agent: Agent):
        pid = await cantilever(agent, examples_dir)
        free = await agent("run", project_id=pid, max_iter=6)
        assert not any("NOT met" in w for w in free["warnings"])
        limit = 0.2 * free["stress_max"]  # far below what the volume can carry
        await agent("set_params", project_id=pid, stress_limit=limit)
        out = await agent("run", project_id=pid, max_iter=12)
        assert out["constraint"] > 0.01
        miss = [w for w in out["warnings"] if "stress limit NOT met" in w]
        assert len(miss) == 1
        assert "raise volfrac or the limit" in miss[0]
        assert "more iterations rarely help" in miss[0]

        # a verdict on a part whose 0.5 cut drops the load is flagged, not quoted as "holds"
        pid = await cantilever(agent, examples_dir, material="PETG")
        await agent("set_params", project_id=pid, stress_limit=3.0)
        out = await agent("run", project_id=pid, max_iter=20)
        assert out["compliance"]["solid"] is None
        assert any("loses a load path" in w for w in out["warnings"])
        assert out["strength"]["verdict"].startswith("unreliable")

    drive(scenario)


class _Summary:
    def __init__(self, **ss):
        self.ss = {"max": 30.0, "location": [1.0, 2.0, 3.0], "material": {"name": "not set"}, **ss}

    def stress_summary(self, run_id):
        return self.ss


def _miss(**ss) -> str:
    from topop.mcp_server import _strength

    out = {"constraint": 0.5}
    info = type("Info", (), {"id": "r1"})()
    _strength(_Summary(stress_limit=10.0, max_over_limit=3.0, **ss), info, out)
    (msg,) = [w for w in out["warnings"] if "NOT met" in w]
    return msg


def test_stress_limit_miss_says_only_what_it_knows():
    bc = {"at_bc": True, "max_excluding_bc": 8.0, "max_excluding_bc_over_limit": 0.8}
    support = _miss(**bc, at_bc_kind="support")
    assert "next to a support" in support and "singularity that no volfrac removes" in support
    assert "a larger support patch" in support and "bearing" not in support
    load = _miss(**bc, at_bc_kind="load")
    assert "distribution='bearing'" in load
    # the part misses the limit away from the boundary too: not "only a singularity"
    both = _miss(**{**bc, "max_excluding_bc_over_limit": 2.84}, at_bc_kind="support")
    assert "no volfrac removes" not in both and "misses the limit too" in both
    assert "raise volfrac" in both and "bearing" not in both
    free = _miss(at_bc=False, max_excluding_bc=30.0, max_excluding_bc_over_limit=3.0)
    assert "in the free design" in free
    unknown = _miss()  # the run's meshes are gone: no claim about where the peak sits
    assert "free design" not in unknown and "load or support" not in unknown
    assert "raise volfrac or the limit" in unknown
