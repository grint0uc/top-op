"""MCP server: an in-process client drives the whole workflow against the MCPServer object."""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import anyio
import numpy as np
import pytest
import trimesh
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from topop.mcp_server import create_server

PNG = b"\x89PNG\r\n\x1a\n"
EXPECTED_TOOLS = {
    "load_mesh", "describe_mesh", "preview_mesh", "create_project", "get_project", "list_projects",
    "set_params", "set_grid", "set_material", "add_load", "add_support", "add_ref_model",
    "remove_load", "remove_support", "remove_ref_model", "voxel_stats", "resolve_selection", "run",
    "get_run", "cancel_run", "result_preview", "export_stl", "export_files", "export_case",
    "load_case", "facet_faces", "result_stress_summary", "show_model", "list_entities",
    "describe_entity", "get_selection", "thicken_region", "remove_entities", "add_zone",
}  # fmt: skip
SUPPORT = {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}
TIP = {"kind": "normal", "direction": [0, 0, 1], "within": [[48, -4, 16], [64, 24, 24]]}


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(d))
    return d


class Agent:
    """Thin wrapper over the MCP client: dict results parsed, errors raised."""

    def __init__(self, client: Client):
        self.client = client

    async def raw(self, tool: str, /, **args):
        return await self.client.call_tool(tool, args)

    async def __call__(self, tool: str, /, **args) -> dict:
        res = await self.raw(tool, **args)
        text = res.content[0].text
        assert not res.is_error, f"{tool} failed: {text}"
        return json.loads(text)

    async def fails(self, tool: str, /, **args) -> str:
        res = await self.raw(tool, **args)
        assert res.is_error, f"{tool} should have failed"
        return res.content[0].text


def drive(scenario):
    """Run `scenario(agent)` against a fresh in-process server."""

    async def main():
        async with Client(create_server()) as client:
            return await scenario(Agent(client))

    return anyio.run(main)


async def setup_cantilever(agent: Agent, examples_dir: Path, **project) -> str:
    mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
    made = await agent(
        "create_project",
        name="cantilever",
        design_mesh_id=mesh["id"],
        **{"elements_along_longest": 16, "max_iter": 50, **project},
    )
    pid = made["project_id"]
    await agent("add_support", project_id=pid, selection=SUPPORT)
    await agent("add_load", project_id=pid, selection=TIP, force=[0, 0, -1])
    return pid


def test_all_tools_listed_with_manual_style_descriptions():
    async def scenario(agent: Agent):
        tools = {t.name: t for t in (await agent.client.list_tools()).tools}
        assert EXPECTED_TOOLS <= set(tools)
        assert all(t.description and len(t.description) > 30 for t in tools.values())
        for name in ("add_load", "add_support", "resolve_selection"):
            doc = tools[name].description
            for needle in ("facets", "normal", "plane", "box", "sphere", "cylinder", "COLUMN-MAJOR",
                           "local Y", "within", "pad", "voxel"):  # fmt: skip
                assert needle in doc, (name, needle)
        assert (
            "Units" in tools["load_mesh"].description or "units" in tools["load_mesh"].description
        )
        assert "150k" in tools["create_project"].description
        params = tools["set_params"].description
        for needle in ("symmetry", "stress_limit", "stress_pnorm", "overhang", "base plate",
                       "mma", "position", "forces optimizer mma"):  # fmt: skip
            assert needle in params, needle
        assert "trim" in tools["export_stl"].description
        assert "design mesh" in tools["export_stl"].description
        describe = tools["describe_mesh"].description
        for needle in ("cylinder", "radius", "axis", "B-rep", "brep_face", "hole"):
            assert needle in describe, needle
        assert "B-rep" in tools["add_support"].description  # SELECTION_HELP: STEP facet ids
        assert "stress_max" in tools["run"].description and "constraint" in tools["run"].description
        assert "mean_solid" in tools["result_stress_summary"].description
        assert "facet_id" in tools["facet_faces"].description

    drive(scenario)


def test_full_workflow(examples_dir, tmp_path):
    async def scenario(agent: Agent):
        mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
        assert len(mesh["id"]) == 16 and mesh["is_watertight"]
        assert (await agent("load_mesh", path=str(examples_dir / "cantilever.stl")))["id"] == mesh[
            "id"
        ]

        desc = await agent("describe_mesh", mesh_id=mesh["id"])
        assert desc["n_facets_total"] == 6 and len(desc["facets"]) == 6
        first = desc["facets"][0]
        assert first["area"] == pytest.approx(1200) and len(first["bbox"]) == 2

        shot = await agent.raw("preview_mesh", mesh_id=mesh["id"], view="+x")
        assert shot.content[0].type == "image"

        project = await agent("create_project", name="t", design_mesh_id=mesh["id"],
                              elements_along_longest=16, max_iter=50)  # fmt: skip
        pid = project["project_id"]
        support = await agent("add_support", project_id=pid, selection=SUPPORT, name="wall")
        assert support["support"]["id"] == "support1" and support["resolved"]["count"] == 49
        load = await agent("add_load", project_id=pid, selection=TIP, force=[0, 0, -1])
        assert load["load"]["selection"]["mesh_id"] == "design"  # defaulted
        assert load["resolved"]["count"] == 28
        assert load["resolved"]["bbox"][0][2] == pytest.approx(21.25)  # top face, h = 3.75

        stats = await agent("voxel_stats", project_id=pid)
        assert (stats["nx"], stats["ny"], stats["nz"]) == (18, 8, 8) and stats["h"] == 3.75
        assert stats["n_active"] == 576 and stats["warnings"] == []
        # max_iter 50 is the upper bound; a plateau stop comes at about 70 % of it
        assert stats["est_typical_s"] == pytest.approx(stats["est_sec_per_iter"] * 37, rel=1e-4)
        assert stats["est_typical_s"] < stats["est_total_s"]
        assert [b["n_nodes"] for b in stats["boundaries"]["loads"]] == [28]
        assert [b["n_nodes"] for b in stats["boundaries"]["supports"]] == [49]

        seen = []

        async def on_progress(progress, total, message):
            seen.append((progress, total))
            messages.append(message)

        messages = []

        res = await agent.client.call_tool(
            "run", {"project_id": pid, "max_iter": 4}, progress_callback=on_progress
        )
        assert not res.is_error, res.content[0].text
        run = json.loads(res.content[0].text)
        assert run["status"] == "done" and run["outcome"] == "max_iter"
        assert run["iterations"] == 4 and [h["it"] for h in run["history"]] == [1, 2, 3, 4]
        assert run["compliance"]["last"] < run["compliance"]["first"]
        assert run["volume"] == pytest.approx(0.3, abs=1e-3)
        assert seen[-1] == (4, 4)  # one progress notification per iteration
        assert messages[0].startswith("it 1/4: compliance ") and " elapsed, " in messages[0]
        assert " s/it" in messages[-1] and messages[-1].endswith("at most 0 s left")
        # max_iter was for this run only
        project_after = await agent("get_project", project_id=pid)
        assert project_after["params"]["max_iter"] == 50
        assert (await agent("get_run", run_id=run["run_id"]))["status"] == "done"

        preview = await agent.raw("result_preview", run_id=run["run_id"], view="iso")
        assert not preview.is_error
        image = preview.content[0]
        assert image.type == "image" and image.mime_type == "image/png"
        assert base64.b64decode(image.data).startswith(PNG)
        assert "orange" in preview.content[1].text

        out = tmp_path / "exports" / "beam.stl"
        written = await agent("export_stl", run_id=run["run_id"], path=str(out), smooth=2)
        assert Path(written["path"]) == out and written["bytes"] == out.stat().st_size
        assert len(trimesh.load(out, force="mesh").faces) == written["triangles"] >= 1

        files = await agent("export_files", run_id=run["run_id"], directory=str(tmp_path / "all"))
        assert set(files["files"]) == {"result.stl", "result.png", "result.vti", "density.npz",
                                       "run.json"} and files["errors"] == {}  # fmt: skip

        case = await agent("export_case", project_id=pid, path=str(tmp_path / "case.json"))
        reloaded = await agent("load_case", path=case["path"])
        assert reloaded["project_id"] != pid and len(reloaded["loads"]) == 1
        assert reloaded["design_mesh"]["mesh_id"] == mesh["id"]

    drive(scenario)


def test_editing_tools(examples_dir):
    async def scenario(agent: Agent):
        pid = await setup_cantilever(agent, examples_dir)
        assert (await agent("set_params", project_id=pid, volfrac=0.4, continuation=True))[
            "params"
        ]["volfrac"] == 0.4
        assert (await agent("set_grid", project_id=pid, elements_along_longest=20))["grid"][
            "elements_along_longest"
        ] == 20
        assert (await agent("set_material", project_id=pid, E=210000.0))["material"]["E"] == 210000
        assert "volfrac" in await agent.fails("set_params", project_id=pid, volfrac=2.0)
        await agent("add_load", project_id=pid, selection=TIP, force=[0, 0, -2], case=1, name="b")
        project = await agent("get_project", project_id=pid)
        assert [x["id"] for x in project["loads"]] == ["load1", "load2"]
        assert (await agent("remove_load", project_id=pid, load_id="load2"))["loads"][0][
            "id"
        ] == "load1"
        assert "no load" in await agent.fails("remove_load", project_id=pid, load_id="load2")
        assert (await agent("remove_support", project_id=pid, support_id="support1"))[
            "supports"
        ] == []
        assert "no supports defined" in await agent.fails("run", project_id=pid)
        assert [p["project_id"] for p in (await agent("list_projects"))["projects"]] == [pid]

    drive(scenario)


def test_selection_shorthand_and_ref_models(examples_dir):
    async def scenario(agent: Agent):
        pid = await setup_cantilever(agent, examples_dir, elements_along_longest=30)
        end = await agent("resolve_selection", project_id=pid,
                          selection={"kind": "box", "min": [59, -1, -1], "max": [61, 21, 21]})  # fmt: skip
        assert end["count"] == 121 and end["bbox"][0][0] == end["bbox"][1][0] == 60
        rod = await agent("resolve_selection", project_id=pid,
                          selection={"kind": "cylinder", "center": [60, 10, 10], "radius": 5,
                                     "height": 4, "axis": "x"})  # fmt: skip
        assert 0 < rod["count"] < end["count"]
        none = await agent("add_support", project_id=pid,
                           selection={"kind": "sphere", "center": [500, 0, 0], "radius": 1})  # fmt: skip
        assert none["resolved"]["count"] == 0 and "pad" in none["resolved"]["hint"]
        assert "kind" in await agent.fails("resolve_selection", project_id=pid,
                                           selection={"kind": "blob"})  # fmt: skip
        assert "unknown mesh" in (await agent.fails("resolve_selection", project_id=pid,
                                  selection={"kind": "facets", "mesh_id": "zz", "facet_ids": [0]}))  # fmt: skip

        before = (await agent("voxel_stats", project_id=pid))["n_active"]
        mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
        # a 10 x 10 x 20 block of the beam as a keep-out: scale (1/6, .5, 1), move to x = 20
        t = [1 / 6, 0, 0, 0, 0, 0.5, 0, 0, 0, 0, 1, 0, 20, 5, 0, 1]
        ref = await agent("add_ref_model", project_id=pid, mesh_id=mesh["id"], mode="keep_out",
                          transform=t, name="hole")  # fmt: skip
        assert ref["ref_model"]["id"] == "ref1" and ref["selection_mesh_id"] == "ref:ref1"
        assert (await agent("voxel_stats", project_id=pid))["n_active"] < before
        unknown = await agent.fails(
            "add_ref_model", project_id=pid, mesh_id="0" * 16, mode="keep_in"
        )
        assert "not found" in unknown
        assert (await agent("remove_ref_model", project_id=pid, ref_id="ref1"))["ref_models"] == []
        assert (await agent("voxel_stats", project_id=pid))["n_active"] == before

    drive(scenario)


def test_errors_are_readable(examples_dir):
    async def scenario(agent: Agent):
        assert "not found" in await agent.fails("load_mesh", path="/no/such/file.stl")
        relative = await agent.fails("load_mesh", path="examples/nothere.stl")
        assert "not found" in relative and str(Path.cwd() / "examples" / "nothere.stl") in relative
        assert "use an absolute path" in relative
        folder = await agent.fails("load_mesh", path=str(examples_dir))
        assert f"is a folder, not a mesh file: {examples_dir}" in folder
        assert "absolute path" not in folder
        assert "not found" in await agent.fails("describe_mesh", mesh_id="deadbeefdeadbeef")
        assert "not found" in await agent.fails("get_project", project_id="nope")
        mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
        bad_view = await agent.fails("preview_mesh", mesh_id=mesh["id"], view="sideways")
        assert "unknown view" in bad_view and "iso" in bad_view
        pid = (await agent("create_project", name="x", design_mesh_id=mesh["id"],
                           elements_along_longest=12))["project_id"]  # fmt: skip
        msg = await agent.fails("add_load", project_id=pid, selection=TIP, force=[0, 0])
        assert "force" in msg and "invalid input" in msg
        msg = await agent.fails("run", project_id=pid)
        assert "project is not runnable" in msg and "no loads defined" in msg
        assert "Fix with add_load/add_support" in msg and "set_params" not in msg
        assert "not found" in await agent.fails("result_preview", run_id="missing")

    drive(scenario)


def test_not_runnable_hint_fits_the_issue():
    from topop.mcp_server import _fix

    rmin = _fix(["rmin 60 is too large: it is in voxels"])
    assert "set_params(rmin=" in rmin and "add_load" not in rmin
    assert "set_grid" in _fix(["grid needs 9 GB, above the 4 GB memory cap"])
    both = _fix(["rmin 60 is too large", "no loads defined"])
    assert "set_params" in both and "add_load" in both


def test_set_params_v02_fields_set_and_clear(examples_dir):
    async def scenario(agent: Agent):
        pid = await setup_cantilever(agent, examples_dir)
        new = (
            await agent(
                "set_params",
                project_id=pid,
                optimizer="mma",
                symmetry=[{"axis": "y", "position": None}, {"axis": "z", "position": 10.0}],
                stress_limit=5.0,
                stress_pnorm=6.0,
                overhang="+z",
            )
        )["params"]
        assert new["optimizer"] == "mma" and new["stress_limit"] == 5.0
        assert new["stress_pnorm"] == 6.0 and new["overhang"] == "+z"
        assert new["symmetry"] == [{"axis": "y", "position": None}, {"axis": "z", "position": 10.0}]
        # omitted fields keep their value
        assert (await agent("set_params", project_id=pid, volfrac=0.4))["params"][
            "overhang"
        ] == "+z"
        notes = (await agent("voxel_stats", project_id=pid))["warnings"]
        assert any("overhang +z" in w and "base plate" in w for w in notes)
        assert not any("forced to mma" in w for w in notes)  # optimizer is already mma
        # 0 / "none" / [] remove a feature
        gone = (
            await agent("set_params", project_id=pid, stress_limit=0, overhang="none", symmetry=[])
        )["params"]
        assert gone["stress_limit"] is None and gone["overhang"] is None and gone["symmetry"] == []
        assert gone["optimizer"] == "mma" and gone["stress_pnorm"] == 6.0
        # oc + stress_limit: valid, with a note
        await agent("set_params", project_id=pid, optimizer="oc", stress_limit=2.0)
        notes = (await agent("voxel_stats", project_id=pid))["warnings"]
        assert any("forced to mma" in w for w in notes)
        # errors are readable
        assert "stress_limit" in await agent.fails("set_params", project_id=pid, stress_limit=-1.0)
        assert "axis" in await agent.fails(
            "set_params", project_id=pid, symmetry=[{"axis": "w", "position": None}]
        )
        assert "stress_pnorm" in await agent.fails("set_params", project_id=pid, stress_pnorm=1.0)
        assert (await agent("get_project", project_id=pid))["params"]["stress_limit"] == 2.0

    drive(scenario)


def test_run_summary_stress_trim_and_stress_summary(examples_dir, tmp_path):
    async def scenario(agent: Agent):
        pid = await setup_cantilever(agent, examples_dir)
        await agent("set_params", project_id=pid, symmetry=[{"axis": "y", "position": None}])
        plain = await agent("run", project_id=pid, max_iter=6)
        assert isinstance(plain["stress_max"], float) and plain["stress_max"] > 0
        assert plain["constraint"] is None  # no stress_limit
        assert all(isinstance(h["stress_max"], float) for h in plain["history"])
        assert "result_stress_summary" in plain["next"]

        s = await agent("result_stress_summary", run_id=plain["run_id"])
        assert set(s) >= {"max", "mean_solid", "location", "cell", "n_solid", "run_id"}
        assert "stress_limit" not in s
        assert s["max"] > s["mean_solid"] > 0 and s["n_solid"] > 0
        x, y, z = s["location"]
        assert 0 <= x <= 60 and -2 <= y <= 22 and -2 <= z <= 22  # inside the beam's voxel box
        # the cell holding the max, read back from density.npz
        files = await agent("export_files", run_id=plain["run_id"], directory=str(tmp_path / "f"))
        assert files["errors"] == {} and files["warnings"] == []
        with np.load(tmp_path / "f" / "density.npz") as z_:
            stress, rho = z_["stress"], z_["rho"]
            origin, h = z_["origin"], float(z_["h"])
        cell = np.unravel_index(int(np.argmax(stress)), stress.shape)
        assert list(cell) == s["cell"] and s["max"] == pytest.approx(stress.max(), rel=1e-5)
        assert np.allclose(s["location"], origin + h * (np.asarray(cell) + 0.5), rtol=1e-4)
        assert s["mean_solid"] == pytest.approx(stress[rho >= 0.5].mean(), rel=1e-4)
        assert b'Name="stress"' in (tmp_path / "f" / "result.vti").read_bytes()

        out = tmp_path / "trimmed.stl"
        saved = await agent("export_stl", run_id=plain["run_id"], path=str(out), trim=True)
        # trimmed (no "not trimmed" note); a 6-iteration result is still in pieces, which the
        # solid checks now report under "warnings" too
        trim_notes = [w for w in saved.get("warnings", []) if "not trimmed" in w]
        assert trim_notes == [] and saved["triangles"] > 0
        mesh = trimesh.load(out, force="mesh")
        assert (mesh.bounds[0] >= -1e-6).all() and (
            mesh.bounds[1] <= [60.000001, 20.000001, 20.000001]
        ).all()
        raw = tmp_path / "raw.stl"
        await agent("export_stl", run_id=plain["run_id"], path=str(raw), trim=False)
        poke = trimesh.load(raw, force="mesh").bounds
        assert (poke[0] < -1e-3).any() or (poke[1] > [60.001, 20.001, 20.001]).any()  # voxel skin
        look = await agent.raw("result_preview", run_id=plain["run_id"], trim=True)
        assert not look.is_error and look.content[0].type == "image"

        # with a stress limit (oc is forced to mma) the run reports the constraint
        await agent("set_params", project_id=pid, stress_limit=3.0)
        limited = await agent("run", project_id=pid, max_iter=3)
        assert isinstance(limited["constraint"], float) and isinstance(limited["stress_max"], float)
        assert any("forced to mma" in w for w in limited["warnings"])
        sl = await agent("result_stress_summary", run_id=limited["run_id"])
        assert sl["stress_limit"] == 3.0 and sl["max_over_limit"] == pytest.approx(sl["max"] / 3.0)

    drive(scenario)


def test_stress_summary_errors_are_readable():
    async def scenario(agent: Agent):
        assert "not found" in await agent.fails("result_stress_summary", run_id="missing")

    drive(scenario)


def test_facet_faces_and_facet_kinds(examples_dir):
    async def scenario(agent: Agent):
        mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
        desc = await agent("describe_mesh", mesh_id=mesh["id"])
        assert [f["kind"] for f in desc["facets"]] == ["plane"] * 6
        assert all(
            "radius" not in f and "axis" not in f and "brep_face" not in f for f in desc["facets"]
        )
        faces = await agent("facet_faces", mesh_id=mesh["id"], facet_id=0)
        assert faces["n_faces"] == desc["facets"][0]["n_faces"] == len(faces["face_ids"]) == 2
        assert max(faces["face_ids"]) < mesh["n_faces"]
        assert "unknown facet" in await agent.fails("facet_faces", mesh_id=mesh["id"], facet_id=99)
        assert "not found" in await agent.fails(
            "facet_faces", mesh_id="deadbeefdeadbeef", facet_id=0
        )

        bracket = await agent("load_mesh", path=str(examples_dir / "bracket.stl"))
        table = await agent("describe_mesh", mesh_id=bracket["id"], top=0)
        holes = [f for f in table["facets"] if f["kind"] == "cylinder"]
        big = max(holes, key=lambda f: f["radius"])
        assert big["radius"] == pytest.approx(6.0, abs=1e-3) and len(big["axis"]) == 3
        got = await agent("facet_faces", mesh_id=bracket["id"], facet_id=big["id"])
        assert got["n_faces"] == big["n_faces"] == len(got["face_ids"]) > 50

    drive(scenario)


def test_step_facets_through_mcp(examples_dir):
    pytest.importorskip("OCP", reason="STEP support not installed (uv sync --extra step)")

    async def scenario(agent: Agent):
        mesh = await agent("load_mesh", path=str(examples_dir / "bracket.step"))
        assert mesh["source"] == "step" and mesh["n_brep_faces"] == 14
        table = await agent("describe_mesh", mesh_id=mesh["id"], top=0)
        assert all(isinstance(f["brep_face"], int) for f in table["facets"])
        hole = next(f for f in table["facets"] if f.get("radius") == pytest.approx(6.0))
        got = await agent("facet_faces", mesh_id=mesh["id"], facet_id=hole["id"], angle_deg=40)
        assert got["n_faces"] == hole["n_faces"]  # angle_deg is ignored for B-rep faces
        pid = (await agent("create_project", name="step", design_mesh_id=mesh["id"],
                           elements_along_longest=40))["project_id"]  # fmt: skip
        sel = {"kind": "facets", "facet_ids": [hole["id"]]}
        resolved = await agent("resolve_selection", project_id=pid, selection=sel)
        assert resolved["count"] > 0

    drive(scenario)


def test_topop_mcp_serves_over_stdio(examples_dir):
    """`topop mcp` as a subprocess: the handshake works and stdout carries nothing but protocol."""

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "topop.cli", "mcp"], env={**os.environ}
        )
        async with Client(params) as client:
            assert EXPECTED_TOOLS <= {t.name for t in (await client.list_tools()).tools}
            res = await client.call_tool("load_mesh", {"path": str(examples_dir / "bracket.stl")})
            assert json.loads(res.content[0].text)["n_faces"] == 1326

    anyio.run(main)


def test_exports_need_absolute_new_paths_of_the_right_type(examples_dir, tmp_path):
    async def scenario(agent: Agent):
        pid = await setup_cantilever(agent, examples_dir, elements_along_longest=12)
        rid = (await agent("run", project_id=pid, max_iter=2))["run_id"]
        msg = await agent.fails("export_stl", run_id=rid, path="out.stl", threshold=0.05)
        assert "must be absolute" in msg and "working directory" in msg
        assert "must be absolute" in await agent.fails("export_case", project_id=pid, path="c.json")
        assert "must be absolute" in await agent.fails("export_files", run_id=rid, directory="o")

        victim = tmp_path / "victim.txt"
        victim.write_text("important notes\n")
        for overwrite in (False, True):
            msg = await agent.fails(
                "export_stl", run_id=rid, path=str(victim), threshold=0.05, overwrite=overwrite
            )
            assert ".stl" in msg
            msg = await agent.fails(
                "export_case", project_id=pid, path=str(victim), overwrite=overwrite
            )
            assert ".json" in msg
        assert victim.read_text() == "important notes\n"

        stl = tmp_path / "part.stl"
        await agent("export_stl", run_id=rid, path=str(stl), threshold=0.05)
        assert "already exists" in await agent.fails(
            "export_stl", run_id=rid, path=str(stl), threshold=0.05
        )
        again = await agent("export_stl", run_id=rid, path=str(stl), threshold=0.05, overwrite=True)
        assert again["bytes"] == stl.stat().st_size
        link = tmp_path / "link.stl"
        link.symlink_to(victim)
        msg = await agent.fails("export_stl", run_id=rid, path=str(link), overwrite=True)
        assert "symbolic link" in msg and victim.read_text() == "important notes\n"

        out = tmp_path / "all"
        await agent("export_files", run_id=rid, directory=str(out), threshold=0.05)
        assert "already exists" in await agent.fails(
            "export_files", run_id=rid, directory=str(out), threshold=0.05
        )
        done = await agent(
            "export_files", run_id=rid, directory=str(out), threshold=0.05, overwrite=True
        )
        assert done["errors"] == {} and len(done["files"]) == 5
        assert "not a directory" in await agent.fails(
            "export_files", run_id=rid, directory=str(stl)
        )

        case = tmp_path / "case.json"
        await agent("export_case", project_id=pid, path=str(case))
        assert "already exists" in await agent.fails("export_case", project_id=pid, path=str(case))
        assert (await agent("export_case", project_id=pid, path=str(case), overwrite=True))["path"]

    drive(scenario)


def test_describe_mesh_in_the_project_frame(examples_dir):
    async def scenario(agent: Agent):
        mesh = await agent("load_mesh", path=str(examples_dir / "cantilever.stl"))
        # rotate 90 deg about z, scale 2, move by (100, 0, 0); column-major
        t = [0, 2, 0, 0, -2, 0, 0, 0, 0, 0, 2, 0, 100, 0, 0, 1]
        made = await agent("create_project", name="placed", design_mesh_id=mesh["id"],
                           elements_along_longest=16, design_transform=t)  # fmt: skip
        pid = made["project_id"]
        raw = await agent("describe_mesh", mesh_id=mesh["id"])
        world = await agent("describe_mesh", mesh_id=mesh["id"], project_id=pid)
        assert raw["frame"] == "mesh" and world["frame"] == "world"
        assert np.allclose(raw["mesh"]["bbox"], [[0, 0, 0], [60, 20, 20]])
        assert np.allclose(world["mesh"]["bbox"], [[60, 0, 0], [100, 120, 40]])
        assert world["mesh"]["volume"] == pytest.approx(8 * 24000)
        assert [f["id"] for f in world["facets"]] == [f["id"] for f in raw["facets"]]
        for r, w in zip(raw["facets"], world["facets"], strict=True):
            (nx, ny, nz), (cx, cy, cz) = r["normal"], r["centroid"]
            assert np.allclose(w["normal"], [-ny, nx, nz], atol=1e-6)
            assert np.allclose(w["centroid"], [100 - 2 * cy, 2 * cx, 2 * cz])
            assert w["area"] == pytest.approx(4 * r["area"])
            lo, hi = np.asarray(w["bbox"])
            assert np.allclose((lo + hi) / 2, w["centroid"])
        # the frame selections are resolved in: facet 0's nodes lie on the face described
        top = world["facets"][0]
        sel = {"kind": "facets", "facet_ids": [top["id"]]}
        nodes = await agent("resolve_selection", project_id=pid, selection=sel)
        axis = int(np.argmax(np.abs(top["normal"])))
        assert nodes["count"] > 0
        assert (
            np.abs(np.asarray(nodes["bbox"])[:, axis] - top["centroid"][axis]).max() <= nodes["h"]
        )
        same = await agent("describe_mesh", mesh_id="design", project_id=pid)
        assert same["facets"] == world["facets"]
        assert "not part of project" in await agent.fails(
            "describe_mesh", mesh_id="0" * 16, project_id=pid
        )

    drive(scenario)


def test_describe_step_mesh_in_the_project_frame(examples_dir):
    pytest.importorskip("OCP", reason="STEP support not installed (uv sync --extra step)")

    async def scenario(agent: Agent):
        mesh = await agent("load_mesh", path=str(examples_dir / "bracket.step"))
        t = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 50, 1]  # up by 50
        pid = (await agent("create_project", name="s", design_mesh_id=mesh["id"],
                           elements_along_longest=12, design_transform=t))["project_id"]  # fmt: skip
        raw = await agent("describe_mesh", mesh_id=mesh["id"], top=0)
        world = await agent("describe_mesh", mesh_id=mesh["id"], top=0, project_id=pid)
        for r, w in zip(raw["facets"], world["facets"], strict=True):
            assert (w["id"], w["brep_face"], w["kind"]) == (r["id"], r["brep_face"], r["kind"])
            assert np.allclose(w["centroid"], np.add(r["centroid"], [0, 0, 50]))
            assert w.get("radius") == r.get("radius") and w["normal"] == r["normal"]

    drive(scenario)


def test_server_info_carries_the_version():
    from topop import __version__

    async def main():
        async with Client(create_server()) as client:
            return client.server_info

    info = anyio.run(main)
    assert info.name == "top-op" and info.version == __version__


def test_progress_message_reports_elapsed_rate_and_time_left():
    from types import SimpleNamespace

    from topop.mcp_server import progress_message

    r = SimpleNamespace(it=10, compliance=12.345, volume=0.3, stress_max=None)
    msg = progress_message(r, 100, 70, 31.0, [0.5, 2.0, 0.4, 0.6, 0.5])
    # median of the last 3 t_iter (0.4, 0.6, 0.5) = 0.5 s/it: 60 its to a plateau, 90 to max_iter
    assert msg == (
        "it 10/100: compliance 12.35, volume 0.300; "
        "31 s elapsed, 0.5 s/it, ~30 s left (at most 45 s)"
    )
    r.it, r.stress_max = 80, 3.5
    msg = progress_message(r, 100, 70, 200.0, [3.0, 3.0, 3.0])
    assert msg.endswith(", stress_max 3.5; 3.3 min elapsed, 3 s/it, at most 60 s left")


def test_run_warm_start_argument(examples_dir):
    async def scenario(agent: Agent):
        pid = await setup_cantilever(agent, examples_dir, elements_along_longest=12)
        first = await agent("run", project_id=pid, max_iter=4)  # auto: nothing converged yet
        assert "warm_started_from" not in first and "warm-started" not in first["message"]
        await agent("set_grid", project_id=pid, elements_along_longest=16)
        warm = await agent("run", project_id=pid, max_iter=4, warm_start=first["run_id"])
        assert warm["warm_started_from"] == first["run_id"]
        assert f"warm-started from run {first['run_id']}" in warm["message"]
        assert (await agent("get_run", run_id=warm["run_id"]))["warm_started_from"] == first[
            "run_id"
        ]
        cold = await agent("run", project_id=pid, max_iter=4, warm_start="off")
        assert "warm_started_from" not in cold
        assert warm["compliance"]["first"] < cold["compliance"]["first"]
        assert "run nope not found" in await agent.fails(
            "run", project_id=pid, max_iter=4, warm_start="nope"
        )

    drive(scenario)
