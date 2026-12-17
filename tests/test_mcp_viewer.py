"""The browser viewer from the MCP side: show_model opens it, the user's clicks reach the AI through
get_selection, and the label-based workflow (show_model -> click/name S# -> add_support/add_load by
label -> R#)."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp import Client

from topop import entities as ent
from topop import mcp_server
from topop.mcp_server import INSTRUCTIONS, create_server
from topop.server import ui_resource
from topop.server.app import app

ENTITY_TOOLS = {"show_model", "list_entities", "describe_entity", "get_selection",
                "thicken_region", "remove_entities"}  # fmt: skip


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(d))
    monkeypatch.setattr(ui_resource, "serve_running", lambda *a, **k: False)
    return d


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Projects show_model opened in the browser (no real server or browser in tests)."""
    seen: list[str] = []

    def fake_open(pid, run_id=None):
        seen.append(pid)
        return {"url": ui_resource.viewer_url(pid, run_id), "served": True, "opened": True}

    monkeypatch.setattr(mcp_server, "open_standalone", fake_open)
    return seen


REAL_SERVE_RUNNING = ui_resource.serve_running


def drive(scenario):
    """`scenario(client)` against a fresh in-process server."""

    async def main():
        async with Client(create_server()) as client:
            return await scenario(client)

    return anyio.run(main)


async def call(client: Client, tool: str, /, **args):
    res = await client.call_tool(tool, args)
    assert not res.is_error, f"{tool} failed: {res.content[0].text}"
    return res


async def data(client: Client, tool: str, /, **args) -> dict:
    return json.loads((await call(client, tool, **args)).content[0].text)


async def fails(client: Client, tool: str, /, **args) -> str:
    res = await client.call_tool(tool, args)
    assert res.is_error, f"{tool} should have failed"
    return res.content[0].text


async def cantilever(client: Client, examples_dir: Path, elements: int = 16) -> str:
    mesh = await data(client, "load_mesh", path=str(examples_dir / "cantilever.stl"))
    made = await data(client, "create_project", name="c", design_mesh_id=mesh["id"],
                      elements_along_longest=elements, max_iter=20)  # fmt: skip
    return made["project_id"]


def test_entity_tools_listed_and_no_viewer_resource():
    async def scenario(client: Client):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert ENTITY_TOOLS <= set(tools)
        # the viewer lives in the browser: no tool carries UI metadata, no resource is served
        assert not any((t.meta or {}).get("ui") for t in tools.values())
        assert (await client.list_resources()).resources == []
        add_load = tools["add_load"].input_schema
        assert "target" in add_load["properties"] and "selection" in add_load["properties"]
        assert set(add_load["required"]) == {"project_id", "force"}

    drive(scenario)


def test_instructions_describe_the_label_workflow():
    for needle in ("show_model", "get_selection", 'target="S3"', "R#", "thicken_region",
                   "S1, S2", "B1", "L1", "F1", "noncommercial", "Licence"):  # fmt: skip
        assert needle.lower() in INSTRUCTIONS.lower(), needle


def test_label_workflow_end_to_end(examples_dir, data_dir, opened):
    async def scenario(client: Client):
        pid = await cantilever(client, examples_dir)
        shown = await call(client, "show_model", project_id=pid)
        text = shown.content[0].text
        assert "S1 plane area 1200" in text and "S6 plane area 400 at (60, 10, 10)" in text
        assert "nothing selected yet" in text and f"/viewer?project={pid}" in text
        assert "viewer opened in the user's browser" in text and opened == [pid]
        sc = shown.structured_content
        assert sc["browser"]["opened"] is True
        assert sc["project_id"] == pid and sc["run_id"] is None and sc["selection"] == []
        assert sc["counts"]["surfaces"] == 6 and "tools" not in sc
        assert len(json.dumps(sc)) < 2_000  # no geometry: the viewer fetches it over REST

        # the viewer reports a click over REST; the AI reads it
        with TestClient(app) as api:
            put = api.put(f"/api/projects/{pid}/selection", json={"labels": ["S5"]})
            assert put.json()["labels"] == ["S5"]
            bad = api.put(f"/api/projects/{pid}/selection", json={"labels": "Q4"})
            assert bad.status_code == 422 and "unknown label kind" in bad.json()["detail"]
        got = await data(client, "get_selection", project_id=pid)
        assert got["labels"] == ["S5"] and got["entities"][0]["normal"] == [-1.0, 0.0, 0.0]
        assert got["source"] == "viewer"

        sup = await data(client, "add_support", project_id=pid, target="S5")
        assert sup["label"] == "F1" and sup["resolved"]["count"] == 49
        assert sup["support"]["selection"] == {
            "kind": "facets", "mesh_id": "design", "facet_ids": [4], "angle_deg": 5.0
        }  # fmt: skip
        load = await data(client, "add_load", project_id=pid, target="S6", force=[0, 0, -1])
        assert load["label"] == "L1" and load["resolved"]["count"] == 49
        again = await data(client, "add_load", project_id=pid, target="S3", force=[0, 0, -1],
                           case=1)  # fmt: skip
        assert again["label"] == "L2"
        assert "exactly one of target" in await fails(
            client, "add_load", project_id=pid, force=[0, 0, -1]
        )
        assert "exactly one of target" in await fails(
            client, "add_support", project_id=pid, target="S1", selection={"kind": "plane",
            "point": [0, 0, 0], "normal": [1, 0, 0]}
        )  # fmt: skip
        assert "unknown label S9: surfaces are S1-S6" in await fails(
            client, "add_load", project_id=pid, target="S9", force=[0, 0, 1]
        )
        assert "expected surfaces" in await fails(
            client, "add_support", project_id=pid, target="B1"
        )

        listed = await data(client, "list_entities", project_id=pid, kind="loads")
        assert [x["label"] for x in listed["loads"]] == ["L1", "L2"]
        assert listed["loads"][0]["targets"] == ["S6"] and "surfaces" not in listed
        await data(client, "remove_load", project_id=pid, load_id="L2")
        assert len((await data(client, "get_project", project_id=pid))["loads"]) == 1

        run = await data(client, "run", project_id=pid)
        assert run["status"] == "done" and "show_model(run_id" in run["next"]
        rid = run["run_id"]
        shown = await call(client, "show_model", run_id=rid, select="R1,S5")
        text = shown.content[0].text
        assert f"result regions from run {rid}" in text and "R1 " in text
        assert "selected in the viewer: R1, S5" in text
        assert shown.structured_content["run_id"] == rid

        regions = await data(client, "list_entities", project_id=pid, kind="regions")
        assert regions["regions"][0]["label"] == "R1" and "polyline" not in regions["regions"][0]
        desc = await data(client, "describe_entity", project_id=pid, label="R1,S6,L1,F1")
        rows = {r["label"]: r for r in desc["entities"]}
        assert len(rows["R1"]["polyline"]) >= 1 and 0 < rows["R1"]["volume_share"] <= 1
        assert rows["S6"]["selection"]["facet_ids"] == [5] and rows["S6"]["triangles"]
        assert rows["L1"]["stored_selection"]["kind"] == "facets"
        assert rows["F1"]["stored_selection"]["facet_ids"] == [4]

        thick = await data(client, "thicken_region", project_id=pid, regions="R1", extra=4.0)
        assert thick["body"] == "B2" and thick["ref_model"]["mode"] == "keep_in"
        stats = await data(client, "voxel_stats", project_id=pid)
        assert stats["n_passive_solid"] > 0
        bodies = await data(client, "list_entities", project_id=pid, kind="bodies")
        assert [b["role"] for b in bodies["bodies"]] == ["design", "keep_in"]
        rerun = await data(client, "run", project_id=pid, max_iter=2)
        assert rerun["status"] == "done"

        removed = await data(client, "remove_entities", project_id=pid, labels="B2,L1")
        assert {r["label"] for r in removed["removed"]} == {"B2", "L1"}
        assert removed["project"]["loads"] == [] and removed["project"]["ref_models"] == []
        assert "B1 is the design part" in await fails(
            client, "remove_entities", project_id=pid, labels="B1"
        )
        assert "unknown label R999: regions are R1-" in await fails(
            client, "describe_entity", project_id=pid, label="R999"
        )
        return pid, rid

    pid, _ = drive(scenario)
    # the browser viewer sees the same selection through REST
    with TestClient(app) as api:
        assert api.get(f"/api/projects/{pid}/selection").json()["labels"] == ["R1", "S5"]
        api.put(f"/api/projects/{pid}/selection", json={"labels": ["S2"]})

    async def after(client: Client):
        return await data(client, "get_selection", project_id=pid)

    assert drive(after)["labels"] == ["S2"]


def test_show_model_text_is_the_whole_answer(examples_dir, opened):
    """show_model's text lists the entities and the browser viewer; get_selection hints at clicks."""

    async def scenario(client: Client):
        pid = await cantilever(client, examples_dir)
        shown = await call(client, "show_model")  # defaults to the latest project
        text = shown.content[0].text
        assert pid in text and "S5 plane" in text and "opened in the user's browser" in text
        assert opened == [pid]
        sel = await data(client, "get_selection")
        assert sel["labels"] == [] and "click" in sel["hint"]

    drive(scenario)


def test_show_model_reports_a_viewer_that_could_not_start(examples_dir, monkeypatch):
    monkeypatch.setattr(
        mcp_server, "open_standalone",
        lambda pid, run_id=None: {"url": "u", "served": False, "opened": False, "error": "busy"},
    )  # fmt: skip

    async def scenario(client: Client):
        pid = await cantilever(client, examples_dir)
        text = (await call(client, "show_model", project_id=pid)).content[0].text
        assert "viewer could not be started (busy)" in text and "topop serve" in text

    drive(scenario)


def test_show_model_without_projects_is_a_readable_error():
    async def scenario(client: Client):
        assert "no projects yet" in await fails(client, "show_model")

    drive(scenario)


def test_viewer_helpers(tmp_path):
    assert ui_resource.viewer_url("p1", "r1", port=9000) == (
        "http://127.0.0.1:9000/viewer?project=p1&run=r1"
    )
    assert "not built" in ui_resource.viewer_html(tmp_path / "none.html")
    assert ui_resource.serve_running(port=1, timeout=0.05) is False  # nothing listens on port 1


def test_add_zone_tool_makes_a_body(examples_dir):
    async def scenario(client: Client):
        pid = await cantilever(client, examples_dir)
        zone = await data(client, "add_zone", project_id=pid, kind="cylinder",
                          center=[30, 10, 10], size=[4, 30], axis=[0, 0, 1])  # fmt: skip
        assert zone["body"] == "B2" and zone["ref_model"]["mode"] == "keep_out"
        bodies = await data(client, "list_entities", project_id=pid, kind="bodies")
        assert [b["role"] for b in bodies["bodies"]] == ["design", "keep_out"]
        assert "size must be 2" in await fails(
            client, "add_zone", project_id=pid, kind="cylinder", center=[0, 0, 0], size=[1]
        )

    drive(scenario)


def test_show_model_of_a_live_run_lets_the_viewer_follow_it(examples_dir, data_dir):
    import functools

    from topop.agent import Session

    session = Session(data_dir)

    async def scenario(client: Client):
        pid = await cantilever(client, examples_dir, elements=20)
        await call(client, "set_params", project_id=pid, tol=1e-9)  # never converges early
        await call(client, "add_support", project_id=pid, target="S5")
        await call(client, "add_load", project_id=pid, target="S6", force=[0, 0, -1])
        async with anyio.create_task_group() as tg:
            tg.start_soon(functools.partial(call, client, "run", project_id=pid, max_iter=2000))
            with anyio.fail_after(60):
                while True:
                    runs = session.list_runs()
                    if runs and runs[-1].status == "running":
                        break
                    await anyio.sleep(0.05)
            rid = runs[-1].id
            shown = await call(client, "show_model", run_id=rid)
            assert "still going" in shown.content[0].text
            assert shown.structured_content["run_id"] == rid  # the viewer follows it
            state = ent.viewer_state(session.store, pid, rid)  # what GET viewer-state returns
            assert state["live_run_id"] == rid
            assert state["run_id"] is None  # no finished run yet
            await call(client, "cancel_run", run_id=rid)

    async def main():
        async with Client(create_server(session)) as client:
            await scenario(client)

    anyio.run(main)


def test_skill_names_only_real_tools():
    import re

    skill = Path(__file__).parents[1] / "plugin/skills/topology-optimization/SKILL.md"
    names = set(re.findall(r"`([a-z_]+)`", skill.read_text())) - {"step"}

    async def scenario(client: Client):
        tools = {t.name for t in (await client.list_tools()).tools}
        assert names and names <= tools, names - tools

    drive(scenario)


def test_open_standalone_serves_in_process_and_opens_once(monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]
    monkeypatch.setenv("TOPOP_PORT", str(unused_port))
    monkeypatch.delenv("TOPOP_NO_BROWSER", raising=False)
    monkeypatch.setattr(ui_resource, "serve_running", REAL_SERVE_RUNNING)
    urls: list[str] = []
    monkeypatch.setattr(ui_resource.webbrowser, "open", lambda u: urls.append(u) or True)
    first = ui_resource.open_standalone("p1", "r1")
    assert first == {"url": f"http://127.0.0.1:{unused_port}/viewer?project=p1&run=r1",
                     "served": True, "opened": True}  # fmt: skip
    assert ui_resource.serve_running(unused_port)  # the in-process server answers /api/health
    assert ui_resource.open_standalone("p1")["opened"] is False  # once per project
    assert urls == [first["url"]]
