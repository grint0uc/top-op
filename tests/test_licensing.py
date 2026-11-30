"""Soft licence keys: signing, verification, status, storage, STL/JSON stamping, CLI, issuer tool."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import stat
import sys
import types
from pathlib import Path

import pytest
import trimesh
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from topop import RELEASE_DATE, __version__, licensing
from topop.cli import main
from topop.core.export import to_stl_bytes
from topop.licensing import License, LicenseError, _b64e

ROOT = Path(__file__).resolve().parent.parent
RELEASE = dt.date.fromisoformat(RELEASE_DATE)


def load_license_tool():
    spec = importlib.util.spec_from_file_location("license_tool", ROOT / "scripts/license_tool.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def signer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv("TOPOP_LICENSE_PUBKEY", licensing.public_key_hex(key))
    return key


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    cfg = tmp_path / "config"
    monkeypatch.setenv("TOPOP_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("TOPOP_LICENSE_KEY", raising=False)
    monkeypatch.setenv("TOPOP_LICENSE_PUBKEY", "")  # no trusted key unless `signer` is used
    return cfg


def payload(**edit) -> dict:
    base = {
        "v": 1,
        "id": "lic-0001",
        "licensee": "Acme Engineering GmbH",
        "plan": "pro",
        "seats": 3,
        "kind": "subscription",
        "issued": "2026-01-15",
        "expires": "2027-01-15",
        "updates_until": None,
    }
    return {**base, **edit}


def raw_key(data: bytes, key: Ed25519PrivateKey) -> str:
    """A key over arbitrary payload bytes (bypasses sign_key's validation)."""
    return f"TOPOP1.{_b64e(data)}.{_b64e(key.sign(data))}"


def cli(*argv: object) -> int:
    with pytest.raises(SystemExit) as exc:
        main([str(a) for a in argv])
    return exc.value.code


# ---- keys and status -----------------------------------------------------------------------------


def test_public_keys_ship_empty_and_env_replaces_them(signer):
    assert licensing.PUBLIC_KEYS == []  # the owner pastes theirs (scripts/license_tool.py keygen)
    assert len(licensing.trusted_keys()) == 1


def test_valid_subscription_round_trip(signer):
    key = licensing.sign_key(payload(), signer)
    assert key.startswith("TOPOP1.") and key.count(".") == 2
    lic = licensing.decode_key(key)
    assert lic == License(
        id="lic-0001",
        licensee="Acme Engineering GmbH",
        plan="pro",
        seats=3,
        kind="subscription",
        issued=dt.date(2026, 1, 15),
        expires=dt.date(2027, 1, 15),
        updates_until=None,
    )
    st = licensing.check_key(key, today=dt.date(2026, 6, 1))
    assert st["status"] == "valid"
    assert st["plan"] == "pro" and st["seats"] == 3 and st["licensee"] == "Acme Engineering GmbH"
    assert st["expires"] == "2027-01-15" and st["updates_until"] is None
    assert "Acme Engineering GmbH" in st["message"] and "2027-01-15" in st["message"]


def test_key_survives_line_wrapping_and_spaces(signer):
    key = licensing.sign_key(payload(), signer)
    wrapped = "  " + "\n".join(key[i : i + 40] for i in range(0, len(key), 40)) + "\n"
    assert licensing.check_key(wrapped, today=dt.date(2026, 6, 1))["status"] == "valid"


def test_subscription_expiry_is_inclusive(signer):
    key = licensing.sign_key(payload(expires="2026-06-30"), signer)
    assert licensing.check_key(key, today=dt.date(2026, 6, 30))["status"] == "valid"
    st = licensing.check_key(key, today=dt.date(2026, 7, 1))
    assert st["status"] == "expired" and "expired on 2026-06-30" in st["message"]
    assert st["licensee"] == "Acme Engineering GmbH"  # genuine, just not current


def test_subscription_without_end_date_never_expires(signer):
    key = licensing.sign_key(payload(expires=None, plan="enterprise"), signer)
    assert licensing.check_key(key, today=dt.date(2099, 1, 1))["status"] == "valid"


def test_perpetual_covers_releases_up_to_updates_until(signer):
    covered = licensing.sign_key(
        payload(kind="perpetual", expires=None, updates_until=RELEASE_DATE), signer
    )
    st = licensing.check_key(covered, today=dt.date(2099, 1, 1))  # perpetual: no expiry
    assert st["status"] == "valid" and st["kind"] == "perpetual"

    older = (RELEASE - dt.timedelta(days=1)).isoformat()
    lapsed = licensing.sign_key(
        payload(kind="perpetual", expires=None, updates_until=older), signer
    )
    st = licensing.check_key(lapsed)
    assert st["status"] == "not_covered"
    assert f"covers versions released up to {older}" in st["message"]
    assert __version__ in st["message"]


def test_evaluate_uses_the_release_date():
    lic = licensing._parse_payload(
        payload(kind="perpetual", expires=None, updates_until="2026-03-01")
    )
    assert licensing.evaluate(lic, release_date="2026-03-01")["status"] == "valid"
    assert licensing.evaluate(lic, release_date="2026-03-02")["status"] == "not_covered"


def test_tampered_payload_is_invalid(signer):
    key = licensing.sign_key(payload(), signer)
    prefix, body, sig = key.split(".")
    forged = json.loads(licensing._b64d(body))
    forged["seats"] = 500
    forged_body = _b64e(json.dumps(forged, separators=(",", ":"), sort_keys=True).encode())
    st = licensing.check_key(f"{prefix}.{forged_body}.{sig}")
    assert st["status"] == "invalid" and "signature does not verify" in st["message"]
    assert st["seats"] is None and st["licensee"] is None  # nothing from a forged payload leaks


def test_key_from_another_signer_is_invalid(signer):
    other = Ed25519PrivateKey.generate()
    st = licensing.check_key(licensing.sign_key(payload(), other))
    assert st["status"] == "invalid" and "signature" in st["message"]


def test_key_rotation_accepts_any_trusted_signer(monkeypatch):
    old, new = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    pubs = f"{licensing.public_key_hex(old)},{licensing.public_key_hex(new)}"
    monkeypatch.setenv("TOPOP_LICENSE_PUBKEY", pubs)
    today = dt.date(2026, 6, 1)
    for k in (old, new):
        assert licensing.check_key(licensing.sign_key(payload(), k), today)["status"] == "valid"


def test_no_trusted_key_configured_says_so():
    key = licensing.sign_key(payload(), Ed25519PrivateKey.generate())
    st = licensing.check_key(key)
    assert st["status"] == "invalid" and "no licence public key" in st["message"]


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("", "empty"),
        ("   \n ", "empty"),
        ("hello world", "not a top-op licence key"),
        ("TOPOP2.abc.def", "not a top-op licence key"),
        ("TOPOP1.abc", "not a top-op licence key"),
        ("TOPOP1.a.b.c", "not a top-op licence key"),
        ("TOPOP1.!!!.???", "damaged"),
        ("TOPOP1..", "damaged"),
        ("TOPOP1.AAAA.AAAA", "signature"),  # decodes, but 3 bytes are no signature
        ("TOPOP1." + "A" * 20000 + ".x", "too long"),
    ],
)
def test_garbage_is_invalid_with_a_message(signer, text, needle):
    st = licensing.check_key(text)
    assert st["status"] == "invalid" and needle in st["message"], st["message"]
    with pytest.raises(LicenseError):
        licensing.decode_key(text)


@pytest.mark.parametrize(
    ("data", "needle"),
    [
        (b"not json", "not valid JSON"),
        (b"\xff\xfe", "not valid JSON"),
        (b"[1, 2]", "not a JSON object"),
        (json.dumps(payload(v=2)).encode(), "format version"),
        (json.dumps(payload(plan="gold")).encode(), "unknown plan"),
        (json.dumps(payload(kind="lease")).encode(), "unknown licence kind"),
        (json.dumps(payload(seats=0)).encode(), "seats"),
        (json.dumps(payload(seats=True)).encode(), "seats"),
        (json.dumps(payload(seats="3")).encode(), "seats"),
        (json.dumps(payload(licensee="  ")).encode(), "licensee"),
        (json.dumps(payload(id=None)).encode(), "'id'"),
        (json.dumps(payload(issued="15/01/2026")).encode(), "'issued'"),
        (json.dumps(payload(expires=20270115)).encode(), "'expires'"),
    ],
)
def test_signed_but_malformed_payload_is_invalid(signer, data, needle):
    st = licensing.check_key(raw_key(data, signer))
    assert st["status"] == "invalid" and needle in st["message"], st["message"]


def test_sign_key_refuses_unusable_payloads(signer):
    with pytest.raises(LicenseError, match="unknown plan"):
        licensing.sign_key(payload(plan="free"), signer)


def test_decode_key_rejects_non_text(signer):
    with pytest.raises(LicenseError, match="text"):
        licensing.decode_key(b"TOPOP1.a.b")  # type: ignore[arg-type]


# ---- storage -------------------------------------------------------------------------------------


def test_status_without_key_is_noncommercial():
    st = licensing.status()
    assert st["status"] == "noncommercial" and st["source"] is None
    assert st["message"] == licensing.NONCOMMERCIAL_NOTICE
    assert "PolyForm Noncommercial" in st["message"] and "PRICING.md" in st["message"]


def test_activate_status_deactivate_round_trip(signer, isolated):
    key = licensing.sign_key(payload(expires="2099-01-01"), signer)
    st = licensing.activate(key)
    assert st["status"] == "valid" and st["source"] == "file"
    path = isolated / "license.key"
    assert path.read_text().strip() == key
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = licensing.status()
    assert again["status"] == "valid" and again["source"] == "file"
    assert key not in json.dumps(again)  # the status never carries the key
    assert licensing.deactivate() is True
    assert licensing.status()["status"] == "noncommercial"
    assert licensing.deactivate() is False


def test_activate_rejects_invalid_and_keeps_the_old_key(signer, isolated):
    good = licensing.sign_key(payload(expires="2099-01-01"), signer)
    licensing.activate(good)
    with pytest.raises(LicenseError):
        licensing.activate("TOPOP1.junk.junk")
    assert (isolated / "license.key").read_text().strip() == good


def test_activate_stores_expired_keys_but_reports_them(signer):
    st = licensing.activate(licensing.sign_key(payload(expires="2020-01-01"), signer))
    assert st["status"] == "expired"
    assert licensing.status()["status"] == "expired"


def test_env_key_takes_precedence(signer, monkeypatch):
    licensing.activate(
        licensing.sign_key(payload(expires="2099-01-01", licensee="File Co"), signer)
    )
    env_key = licensing.sign_key(payload(expires="2099-01-01", licensee="Env Co"), signer)
    monkeypatch.setenv("TOPOP_LICENSE_KEY", env_key)
    st = licensing.status()
    assert st["licensee"] == "Env Co" and st["source"] == "env"


def test_garbled_key_file_is_invalid_not_a_crash(isolated, signer):
    isolated.mkdir(parents=True)
    (isolated / "license.key").write_bytes(b"\x00\xffgarbage")
    st = licensing.status()
    assert st["status"] == "invalid" and st["source"] == "file" and st["message"]


def test_platform_config_dirs():
    home = Path("/home/u")
    env = {"APPDATA": "/appdata", "XDG_CONFIG_HOME": "/xdg"}
    pcd = licensing.platform_config_dir
    assert pcd("darwin", "posix", env, home) == home / "Library/Application Support/top-op"
    assert pcd("win32", "nt", env, home) == Path("/appdata/top-op")
    assert pcd("win32", "nt", {}, home) == home / "AppData/Roaming/top-op"
    assert pcd("linux", "posix", env, home) == Path("/xdg/top-op")
    assert pcd("linux", "posix", {}, home) == home / ".config/top-op"


def test_config_dir_override_and_default(monkeypatch, tmp_path):
    monkeypatch.setenv("TOPOP_CONFIG_DIR", str(tmp_path / "x"))
    assert licensing.key_file() == tmp_path / "x" / "license.key"
    monkeypatch.delenv("TOPOP_CONFIG_DIR")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    if sys.platform != "darwin" and os.name != "nt":
        assert licensing.config_dir() == tmp_path / "xdg" / "top-op"


# ---- what exports carry --------------------------------------------------------------------------


def test_stl_header_and_license_field(signer):
    st = licensing.status()
    assert licensing.stl_header(st) == f"top-op {__version__} non-commercial use"
    assert licensing.license_field(st) == {
        "status": "noncommercial",
        "licensee": None,
        "plan": None,
        "license_id": None,
        "notice": licensing.NONCOMMERCIAL_NOTICE,
        "top_op": __version__,
    }
    licensing.activate(
        licensing.sign_key(payload(expires="2099-01-01", licensee="Müller AG"), signer)
    )
    st = licensing.status()
    assert licensing.stl_header(st) == f"top-op {__version__} licensed to Muller AG"
    field = licensing.license_field(st)
    assert field["status"] == "valid" and field["licensee"] == "Müller AG"
    assert field["notice"] is None and field["license_id"] == "lic-0001"


def test_stl_header_is_80_bytes_at_most(signer):
    licensing.activate(
        licensing.sign_key(payload(expires="2099-01-01", licensee="X" * 200), signer)
    )
    assert len(licensing.stl_header()) == 80


def test_notice_lines(signer):
    assert licensing.notice() == licensing.NONCOMMERCIAL_NOTICE
    licensing.activate(licensing.sign_key(payload(expires="2020-01-01"), signer))
    line = licensing.notice()
    assert line and "expired" in line and "non-commercial use only" in line and "\n" not in line
    assert line.count(licensing.PRICING_URL) == 1
    licensing.activate(licensing.sign_key(payload(expires="2099-01-01"), signer))
    assert licensing.notice() is None
    bad = licensing.notice({"status": "invalid", "message": "invalid licence key: damaged"})
    assert bad and bad.count(licensing.PRICING_URL) == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_activate_never_writes_a_world_readable_key(signer, isolated, monkeypatch):
    seen: list[int] = []
    real_replace = os.replace

    def spy(src, dst):  # the temp file's mode just before it becomes license.key
        seen.append(stat.S_IMODE(os.stat(src).st_mode))
        real_replace(src, dst)

    monkeypatch.setattr(licensing.os, "replace", spy)
    old_umask = os.umask(0o000)  # the worst case: nothing masked
    try:
        (isolated / "license.tmp").parent.mkdir(parents=True, exist_ok=True)
        (isolated / "license.tmp").write_text("stale")  # left over from a crash
        os.chmod(isolated / "license.tmp", 0o666)
        licensing.activate(licensing.sign_key(payload(expires="2099-01-01"), signer))
    finally:
        os.umask(old_umask)
    assert seen == [0o600]
    assert stat.S_IMODE((isolated / "license.key").stat().st_mode) == 0o600


def test_activate_creates_a_private_config_dir(signer, isolated):
    assert not isolated.exists()
    licensing.activate(licensing.sign_key(payload(expires="2099-01-01"), signer))
    if os.name == "posix":
        assert stat.S_IMODE(isolated.stat().st_mode) == 0o700


def test_to_stl_bytes_header_parameter():
    mesh = trimesh.creation.box()
    plain = to_stl_bytes(mesh)
    assert plain[:80] == b"\x00" * 80  # default unchanged
    stamped = to_stl_bytes(mesh, "top-op test header")
    assert stamped[:80] == b"top-op test header".ljust(80) and stamped[80:] == plain[80:]
    assert len(to_stl_bytes(mesh, "y" * 120)) == len(plain)
    with pytest.raises(ValueError, match="solid"):
        to_stl_bytes(mesh, "solid part")
    back = trimesh.load(trimesh.util.wrap_as_stream(stamped), file_type="stl", force="mesh")
    assert len(back.faces) == len(mesh.faces)


def test_stamp_stl_only_touches_binary_stl():
    data = to_stl_bytes(trimesh.creation.box())
    stamped = licensing.stamp_stl(data, "top-op hello")
    assert stamped[:12] == b"top-op hello" and stamped[80:] == data[80:]
    ascii_stl = trimesh.exchange.stl.export_stl_ascii(trimesh.creation.box()).encode()
    assert licensing.stamp_stl(ascii_stl, "x") == ascii_stl
    assert licensing.stamp_stl(b"short", "x") == b"short"
    assert licensing.stamp_stl(data[:-1], "x") == data[:-1]  # truncated: not ours to touch


# ---- CLI -----------------------------------------------------------------------------------------


def test_cli_license_status_activate_deactivate(signer, isolated, capsys, tmp_path):
    assert cli("license", "status") == 0
    assert "noncommercial" in capsys.readouterr().out

    key = licensing.sign_key(payload(expires="2099-01-01"), signer)
    assert cli("license", "activate", key) == 0
    out = capsys.readouterr().out
    assert "valid" in out and "Acme Engineering GmbH" in out and str(isolated) in out

    assert cli("license", "status", "--json") == 0
    st = json.loads(capsys.readouterr().out)
    assert st["status"] == "valid" and st["plan"] == "pro" and key not in json.dumps(st)

    assert cli("license", "deactivate") == 0
    assert "removed" in capsys.readouterr().out
    assert cli("license", "deactivate") == 0
    assert "no stored licence key" in capsys.readouterr().out

    key_txt = tmp_path / "key.txt"
    key_txt.write_text(key + "\n")
    assert cli("license", "activate", key_txt) == 0
    assert licensing.status()["status"] == "valid"


def test_cli_activate_invalid_exits_2(signer, capsys):
    assert cli("license", "activate", "TOPOP1.nope.nope") == 2
    err = capsys.readouterr().err
    assert "invalid licence key" in err and "Traceback" not in err
    assert licensing.status()["status"] == "noncommercial"


def test_cli_run_and_serve_print_the_notice(signer, capsys, tmp_path, monkeypatch):
    assert cli("run", tmp_path / "missing.json") == 2
    captured = capsys.readouterr()
    assert licensing.NONCOMMERCIAL_NOTICE in captured.err
    assert licensing.NONCOMMERCIAL_NOTICE not in captured.out

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    assert cli("serve", "--port", 0) == 0
    assert captured.err.count("non-commercial") == 1
    assert licensing.NONCOMMERCIAL_NOTICE in capsys.readouterr().err

    licensing.activate(licensing.sign_key(payload(expires="2099-01-01"), signer))
    assert cli("run", tmp_path / "missing.json") == 2
    assert "non-commercial" not in capsys.readouterr().err


def test_cli_app_delegates_to_desktop(monkeypatch):
    calls = []

    def fake_main(port=None, smoke=False):
        calls.append((port, smoke))
        return 7

    monkeypatch.setitem(sys.modules, "topop.desktop", types.SimpleNamespace(main=fake_main))
    assert cli("app") == 7
    assert cli("app", "--port", 8123, "--smoke") == 7
    assert calls == [(None, False), (8123, True)]


def test_cli_run_stamps_stl_header_and_run_json(examples_dir, signer, tmp_path, capsys):
    out = tmp_path / "out"
    case = examples_dir / "cantilever.json"
    args = ["run", case, "--out", out, "--max-iter", 2, "--resolution", 12, "--quiet"]
    assert cli(*args, "--threshold", 0.05) == 0
    stl = (out / "result.stl").read_bytes()
    assert stl[:80].rstrip() == f"top-op {__version__} non-commercial use".encode()
    assert len(trimesh.load(out / "result.stl", force="mesh").faces) > 0
    run = json.loads((out / "run.json").read_text())
    assert run["license"]["status"] == "noncommercial" and "project" in run and "run" in run

    licensing.activate(licensing.sign_key(payload(expires="2099-01-01"), signer))
    capsys.readouterr()
    again = tmp_path / "again"
    rerun = ["run", out / "run.json", "--out", again, "--max-iter", 1, "--quiet"]
    assert cli(*rerun, "--threshold", 0.05) == 0
    stl = (again / "result.stl").read_bytes()
    assert stl[:80].rstrip() == f"top-op {__version__} licensed to Acme Engineering GmbH".encode()
    run = json.loads((again / "run.json").read_text())
    assert run["license"]["licensee"] == "Acme Engineering GmbH"


# ---- issuer tool ---------------------------------------------------------------------------------


def test_license_tool_keygen_issue_verify(tmp_path, monkeypatch, capsys):
    tool = load_license_tool()
    pem = tmp_path / "secrets" / "signing.pem"
    assert tool.main(["keygen", "--out", str(pem)]) == 0
    pub = capsys.readouterr().out.strip()
    assert len(bytes.fromhex(pub)) == 32
    if os.name == "posix":
        assert stat.S_IMODE(pem.stat().st_mode) == 0o600
    assert b"PRIVATE KEY" in pem.read_bytes()
    before = pem.read_bytes()
    assert tool.main(["keygen", "--out", str(pem)]) == 1  # never overwrites a signing key
    assert pem.read_bytes() == before
    assert "refusing to overwrite" in capsys.readouterr().err

    monkeypatch.setenv("TOPOP_LICENSE_PUBKEY", pub)
    common = ["issue", "--key", str(pem), "--licensee", "Studio Nord", "--plan", "indie"]
    assert (
        tool.main([*common, "--kind", "subscription", "--months", "12", "--issued", "2026-01-31"])
        == 0
    )
    key = capsys.readouterr().out.strip()
    lic = licensing.decode_key(key)
    assert lic.licensee == "Studio Nord" and lic.plan == "indie" and lic.seats == 1
    assert lic.issued == dt.date(2026, 1, 31) and lic.expires == dt.date(2027, 1, 31)
    assert lic.updates_until is None

    perpetual = [*common, "--kind", "perpetual", "--seats", "2", "--issued", "2026-01-31"]
    assert tool.main([*perpetual, "--months", "1"]) == 0
    lic = licensing.decode_key(capsys.readouterr().out.strip())
    assert lic.kind == "perpetual" and lic.updates_until == dt.date(2026, 2, 28)
    assert lic.expires is None and lic.seats == 2

    assert tool.main(["verify", key]) == 0
    out = capsys.readouterr().out
    assert '"licensee": "Studio Nord"' in out
    assert (
        tool.main(
            ["verify", key, "--pubkey", licensing.public_key_hex(Ed25519PrivateKey.generate())]
        )
        == 1
    )
    assert "invalid" in capsys.readouterr().out


def test_license_tool_keygen_refuses_a_git_work_tree(tmp_path, capsys):
    tool = load_license_tool()
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    pem = tmp_path / "repo" / "sub" / "signing.pem"
    assert tool.main(["keygen", "--out", str(pem)]) == 1
    assert "git work tree" in capsys.readouterr().err
    assert not pem.exists()
    assert tool.git_work_tree(ROOT / "topop") == ROOT


def test_license_tool_refuses_email_licensee_and_bad_pem(tmp_path, capsys):
    tool = load_license_tool()
    pem = tmp_path / "k.pem"
    assert tool.main(["keygen", "--out", str(pem)]) == 0
    args = ["issue", "--key", str(pem), "--plan", "pro", "--kind", "perpetual"]
    assert tool.main([*args, "--licensee", "someone@example.com"]) == 2
    bogus = tmp_path / "bogus.pem"
    bogus.write_text("not a key")
    assert tool.main(["issue", "--key", str(bogus), "--plan", "pro", "--kind", "perpetual",
                      "--licensee", "X"]) == 1  # fmt: skip
    assert "cannot load signing key" in capsys.readouterr().err


def test_add_months_clamps_to_month_end():
    tool = load_license_tool()
    assert tool.add_months(dt.date(2026, 1, 31), 1) == dt.date(2026, 2, 28)
    assert tool.add_months(dt.date(2027, 12, 15), 2) == dt.date(2028, 2, 15)
    assert tool.add_months(dt.date(2026, 5, 1), 12) == dt.date(2027, 5, 1)


def test_cli_struts_stamps_stl_header_and_report(examples_dir, tmp_path, capsys):
    out = tmp_path / "out"
    args = ["run", examples_dir / "cantilever.json", "--out", out, "--max-iter", 10, "--quiet"]
    assert cli(*args, "--resolution", 16) == 0
    assert cli("struts", out) == 0
    stl = (out / "struts.stl").read_bytes()
    assert stl[:80].rstrip() == f"top-op {__version__} non-commercial use".encode()
    report = json.loads((out / "struts.json").read_text())
    assert report["license"]["status"] == "noncommercial" and report["bars"]


def test_gui_and_mcp_exports_carry_the_licence_notice(signer):
    """The STL a GUI or MCP user downloads is stamped like the CLI's, and so is struts.json."""
    import time

    from fastapi.testclient import TestClient

    from topop.agent import Session
    from topop.server.app import app

    with TestClient(app) as api:
        pid = api.post("/api/examples/cantilever/project").json()["id"]
        grid = api.get(f"/api/projects/{pid}").json()["grid"]
        api.patch(
            f"/api/projects/{pid}",
            json={"grid": {**grid, "elements_along_longest": 16}, "params": {"max_iter": 8}},
        )
        rid = api.post("/api/runs", json={"project_id": pid}).json()["id"]
        for _ in range(600):
            if api.get(f"/api/runs/{rid}").json()["status"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.05)
        assert api.get(f"/api/runs/{rid}").json()["status"] == "done"
        stl = api.get(f"/api/runs/{rid}/result.stl", params={"threshold": 0.05}).content
        assert stl[:80].rstrip() == f"top-op {__version__} non-commercial use".encode()

        session = Session()  # same data dir as the server: the MCP tools' backend
        mcp_stl, _ = session.export_stl(rid, threshold=0.05)
        assert mcp_stl[:80].rstrip() == stl[:80].rstrip()

        licensing.activate(licensing.sign_key(payload(expires="2099-01-01"), signer))
        stl = api.get(f"/api/runs/{rid}/result.stl", params={"threshold": 0.05}).content
        assert (
            stl[:80].rstrip() == f"top-op {__version__} licensed to Acme Engineering GmbH".encode()
        )
        res = api.post(f"/api/runs/{rid}/struts", json={"mode": "skeleton"})
        assert res.status_code == 200, res.text
        struts = api.get(f"/api/runs/{rid}/struts.stl").content
        assert struts[:80].rstrip() == stl[:80].rstrip()
        report = json.loads(session.store.run_dir.joinpath(f"{rid}.struts.json").read_text())
        assert report["license"]["status"] == "valid" and report["run_id"] == rid
