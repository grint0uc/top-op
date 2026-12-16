"""/api/about, /api/license, /api/diagnostics, the update check and the MCP `about` tool."""

from __future__ import annotations

import io
import json
from pathlib import Path

import anyio
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from mcp import Client

from topop import RELEASE_DATE, __version__, licensing
from topop.server import routes_meta
from topop.server.app import app

LICENSE_KEYS = {
    "status", "license_id", "plan", "licensee", "seats", "kind", "issued", "expires",
    "updates_until", "message", "source",
}  # fmt: skip


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("TOPOP_CONFIG_DIR", str(home / ".config" / "top-op"))
    monkeypatch.setenv("TOPOP_DATA_DIR", str(home / "data"))
    monkeypatch.delenv("TOPOP_LICENSE_KEY", raising=False)
    monkeypatch.delenv("TOPOP_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("TOPOP_LICENSE_PUBKEY", "")
    routes_meta._reset_update_cache()
    yield home
    routes_meta._reset_update_cache()


@pytest.fixture
def api() -> TestClient:
    with TestClient(app) as client:
        yield client


@pytest.fixture
def signer(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv("TOPOP_LICENSE_PUBKEY", licensing.public_key_hex(key))
    return key


def make_key(signer: Ed25519PrivateKey, **edit) -> str:
    payload = {
        "v": 1,
        "id": "lic-42",
        "licensee": "Fab Lab Oy",
        "plan": "indie",
        "seats": 1,
        "kind": "subscription",
        "issued": "2026-01-01",
        "expires": "2099-01-01",
        "updates_until": None,
        **edit,
    }
    return licensing.sign_key(payload, signer)


# ---- about / license -----------------------------------------------------------------------------


def test_about_without_key(api):
    res = api.get("/api/about")
    assert res.status_code == 200
    body = res.json()
    assert body["version"] == __version__ and body["release_date"] == RELEASE_DATE
    assert body["update"] is None  # TOPOP_UPDATE_CHECK unset: no network
    assert body["pricing_url"] == licensing.PRICING_URL
    assert set(body["license"]) == LICENSE_KEYS
    assert body["license"]["status"] == "noncommercial"
    assert body["license"]["message"] == licensing.NONCOMMERCIAL_NOTICE


def test_post_get_delete_license(api, signer, isolated):
    key = make_key(signer)
    res = api.post("/api/license", json={"key": key})
    assert res.status_code == 200, res.text
    st = res.json()
    assert set(st) == LICENSE_KEYS
    assert st["status"] == "valid" and st["licensee"] == "Fab Lab Oy" and st["plan"] == "indie"
    assert st["source"] == "file" and key not in res.text
    assert (isolated / ".config" / "top-op" / "license.key").is_file()

    about = api.get("/api/about").json()
    assert about["license"]["status"] == "valid" and about["license"]["seats"] == 1

    res = api.delete("/api/license")
    assert res.status_code == 200 and res.json()["status"] == "noncommercial"
    assert api.delete("/api/license").json()["status"] == "noncommercial"  # idempotent


def test_post_expired_and_not_covered_keys_are_stored_and_reported(api, signer):
    res = api.post("/api/license", json={"key": make_key(signer, expires="2020-02-02")})
    assert res.status_code == 200 and res.json()["status"] == "expired"
    old = make_key(signer, kind="perpetual", expires=None, updates_until="2020-01-01")
    res = api.post("/api/license", json={"key": old})
    st = res.json()
    assert res.status_code == 200 and st["status"] == "not_covered"
    assert "covers versions released up to 2020-01-01" in st["message"]


@pytest.mark.parametrize(
    "body",
    [{"key": "garbage"}, {"key": ""}, {"key": "TOPOP1.AAAA.AAAA"}],
)
def test_post_invalid_key_is_422_with_message(api, signer, body):
    res = api.post("/api/license", json=body)
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert isinstance(detail, str) and detail.startswith("invalid licence key")
    assert api.get("/api/about").json()["license"]["status"] == "noncommercial"


def test_post_key_from_unknown_signer_is_422(api, signer):
    res = api.post("/api/license", json={"key": make_key(Ed25519PrivateKey.generate())})
    assert res.status_code == 422 and "signature" in res.json()["detail"]


@pytest.mark.parametrize("body", [{}, {"key": 5}, {"key": "x", "extra": 1}])
def test_post_license_body_is_validated(api, body):
    assert api.post("/api/license", json=body).status_code == 422


def test_cross_site_license_post_is_refused(api, signer):
    res = api.post(
        "/api/license", json={"key": make_key(signer)}, headers={"Origin": "https://evil.example"}
    )
    assert res.status_code == 403


# ---- update check --------------------------------------------------------------------------------


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_update_check_only_when_enabled_and_cached(api, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout):
        calls.append((req.full_url, timeout))
        body = {
            "tag_name": "v99.0.0",
            "html_url": "https://github.com/grint0uc/top-op/releases/v99",
        }
        return FakeResponse(json.dumps(body).encode())

    monkeypatch.setattr(routes_meta.urllib.request, "urlopen", fake_urlopen)
    assert api.get("/api/about").json()["update"] is None and calls == []

    monkeypatch.setenv("TOPOP_UPDATE_CHECK", "1")
    update = api.get("/api/about").json()["update"]
    assert update == {
        "latest": "99.0.0",
        "url": "https://github.com/grint0uc/top-op/releases/v99",
        "available": True,
    }
    assert api.get("/api/about").json()["update"] == update
    assert calls == [(routes_meta.RELEASES_API, 3.0)]  # cached: one request


def test_update_check_same_version_is_not_available(monkeypatch):
    monkeypatch.setenv("TOPOP_UPDATE_CHECK", "1")
    body = {"tag_name": f"v{__version__}", "html_url": "https://github.com/x"}
    monkeypatch.setattr(
        routes_meta.urllib.request,
        "urlopen",
        lambda req, timeout: FakeResponse(json.dumps(body).encode()),
    )
    info = routes_meta.check_update()
    assert info is not None and info.latest == __version__ and info.available is False


@pytest.mark.parametrize(
    "failure",
    [
        OSError("offline"),
        TimeoutError("slow"),
        ValueError("bad"),
        b"not json",
        b'{"tag_name": 3}',
        b'{"tag_name": "v1", "html_url": "javascript:alert(1)"}',
    ],
)
def test_update_check_failures_are_silent(api, monkeypatch, failure):
    monkeypatch.setenv("TOPOP_UPDATE_CHECK", "1")

    def fake_urlopen(req, timeout):
        if isinstance(failure, Exception):
            raise failure
        return FakeResponse(failure)

    monkeypatch.setattr(routes_meta.urllib.request, "urlopen", fake_urlopen)
    res = api.get("/api/about")
    assert res.status_code == 200 and res.json()["update"] is None


def test_version_tuple():
    vt = routes_meta._version_tuple
    assert vt("v0.3.0") == (0, 3, 0) and vt("1.10.2rc1") == (1, 10, 2) and vt("x") == ()
    assert vt("0.10.0") > vt("0.9.9")


# ---- diagnostics ---------------------------------------------------------------------------------


def test_diagnostics_bundle(api, signer, isolated):
    key = make_key(signer)
    assert api.post("/api/license", json={"key": key}).status_code == 200
    res = api.get("/api/diagnostics")
    assert res.status_code == 200
    d = res.json()
    assert d["top_op"]["version"] == __version__ and d["top_op"]["release_date"] == RELEASE_DATE
    assert d["python"]["version"].count(".") == 2
    assert d["platform"]["system"] and d["platform"]["machine"] is not None
    for pkg in ("numpy", "scipy", "trimesh"):
        assert d["packages"][pkg], pkg
    assert d["threads"]["cpu_count"] >= 1
    assert isinstance(d["step_support"], bool)
    lic = d["license"]
    assert lic["status"] == "valid" and lic["plan"] and lic["licensee"] is None
    assert lic["license_id"] is None and "Fab Lab" not in res.text and "lic-42" not in res.text
    assert "seat" in lic["message"] and "withheld" in lic["message"]
    assert key not in res.text and key.split(".")[1] not in res.text  # never the key
    # home directory redacted everywhere
    assert str(isolated) not in res.text
    assert d["data_dir"] == "~/data" and d["config_dir"] == "~/.config/top-op"


def test_redact():
    home = "/home/alice"
    obj = {"a": "/home/alice/x", "b": ["/home/alice", 3, None], "c": ("/home/alicex/y",)}
    assert routes_meta.redact(obj, home) == {"a": "~/x", "b": ["~", 3, None], "c": ["~x/y"]}
    assert routes_meta.redact("/srv/data", "/") == "/srv/data"  # a root home is not redacted


def test_openapi_lists_meta_routes(api):
    spec = api.get("/openapi.json").json()
    assert {"get"} <= set(spec["paths"]["/api/about"])
    assert {"post", "delete"} <= set(spec["paths"]["/api/license"])
    assert {"get"} <= set(spec["paths"]["/api/diagnostics"])
    for name in ("About", "LicenseStatus", "LicenseIn", "UpdateInfo", "Diagnostics"):
        assert name in spec["components"]["schemas"], name


# ---- MCP -----------------------------------------------------------------------------------------


def test_mcp_about_tool(signer):
    from topop.mcp_server import create_server

    licensing.activate(make_key(signer))

    async def scenario():
        async with Client(create_server()) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert "about" in tools
            res = await client.call_tool("about", {})
            assert not res.is_error
            return json.loads(res.content[0].text)

    out = anyio.run(scenario)
    assert out["version"] == __version__ and out["release_date"] == RELEASE_DATE
    assert out["license"]["status"] == "valid" and out["license"]["licensee"] == "Fab Lab Oy"
    assert out["pricing_url"] == licensing.PRICING_URL


def test_mcp_diagnostics_and_samples_tools(signer):
    from topop.mcp_server import create_server

    licensing.activate(make_key(signer))

    async def scenario():
        async with Client(create_server()) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert {"diagnostics", "list_samples", "open_sample"} <= tools
            diag = await client.call_tool("diagnostics", {})
            samples = await client.call_tool("list_samples", {})
            opened = await client.call_tool("open_sample", {"sample_id": "cantilever"})
            missing = await client.call_tool("open_sample", {"sample_id": "nope"})
            return diag, samples, opened, missing

    diag, samples, opened, missing = anyio.run(scenario)
    d = json.loads(diag.content[0].text)
    assert d["top_op"]["version"] == __version__ and d["license"]["status"] == "valid"
    assert "Fab Lab" not in diag.content[0].text and d["license"]["licensee"] is None
    rows = json.loads(samples.content[0].text)["samples"]
    assert [r["id"] for r in rows] == ["bracket", "cantilever", "beam"]
    assert all(Path(r["path"]).is_file() for r in rows)
    project = json.loads(opened.content[0].text)
    assert not opened.is_error and project["name"] == "Cantilever beam"
    assert missing.is_error and "available: bracket" in missing.content[0].text


def test_cli_diagnostics_and_samples(signer, capsys):
    from topop.cli import main

    licensing.activate(make_key(signer))
    for argv in (["diagnostics", "--json"], ["samples", "--json"], ["diagnostics"], ["samples"]):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 0, argv
        out = capsys.readouterr().out
        assert "Fab Lab" not in out
        if argv == ["diagnostics", "--json"]:
            d = json.loads(out)
            assert d["top_op"]["version"] == __version__ and d["license"]["plan"] == "indie"
        elif argv == ["samples", "--json"]:
            assert {r["id"] for r in json.loads(out)} == {"bracket", "cantilever", "beam"}
        elif argv == ["diagnostics"]:
            assert "license.status" in out and "valid" in out
        else:
            assert "topop run bracket" in out


def test_cli_run_accepts_a_sample_id(tmp_path, capsys):
    from topop.cli import main

    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        main(["run", "beam", "--out", str(out), "--max-iter", "1", "--resolution", "12",
              "--quiet", "--threshold", "0.05"])  # fmt: skip
    assert exc.value.code == 0
    assert (out / "result.stl").is_file()
    assert "status      done" in capsys.readouterr().out
