import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "plugin" / "bin" / "topop-mcp.sh"
SH = shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None or os.name == "nt", reason="needs a POSIX sh")

# stands in for uv: logs its argv; ONLINE/OFFLINE=0 makes that kind of `--help` check fail
FAKE_UV = """#!/bin/sh
echo "$*" >> "$LOG"
case " $* " in
  *" --help "*)
    case " $* " in *" --offline "*) [ "${OFFLINE:-1}" = 1 ] ;; *) [ "${ONLINE:-1}" = 1 ] ;; esac
    exit ;;
esac
echo SERVER
"""


@pytest.fixture
def env(tmp_path):
    uv = tmp_path / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "TOPOP_UV": str(uv),
        "TOPOP_PLUGIN_DATA": str(tmp_path / "data"),
        "LOG": str(tmp_path / "log"),
    }


def launch(env, **extra):
    return subprocess.run(
        [SH, str(LAUNCHER)],
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def calls(env):
    p = Path(env["LOG"])
    return p.read_text().splitlines() if p.exists() else []


def test_mcp_json_runs_the_launcher():
    cfg = json.loads((ROOT / "plugin" / ".mcp.json").read_text())["mcpServers"]["top-op"]
    assert cfg["command"] == "sh"
    assert cfg["args"] == ["${CLAUDE_PLUGIN_ROOT}/bin/topop-mcp.sh"]
    assert cfg["env"]["TOPOP_LICENSE_KEY"] == "${user_config.licence_key}"
    assert os.access(LAUNCHER, os.X_OK)


def test_first_start_updates_then_starts_offline(env):
    r = launch(env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "SERVER\n"  # stdout is the MCP channel: nothing else may reach it
    log = calls(env)
    assert len(log) == 3
    assert "--refresh-package topop" in log[0] and log[0].endswith("topop --help")
    assert "--offline" in log[1] and log[1].endswith("topop --help")
    assert log[2].startswith("tool run --offline --from https://") and log[2].endswith("topop mcp")
    assert (Path(env["TOPOP_PLUGIN_DATA"]) / "last-update").exists()
    assert "first start" in r.stderr


def test_recent_update_skips_the_network(env):
    launch(env)
    Path(env["LOG"]).unlink()
    r = launch(env)
    assert r.stdout == "SERVER\n"
    assert not any("--refresh-package" in c for c in calls(env))
    Path(env["LOG"]).unlink()
    launch(env, TOPOP_REFRESH_MINUTES="0")
    assert any("--refresh-package" in c for c in calls(env))


def test_offline_with_cache_still_starts(env):
    r = launch(env, ONLINE="0")
    assert r.returncode == 0
    assert r.stdout == "SERVER\n"
    assert "could not update" in r.stderr
    assert not (Path(env["TOPOP_PLUGIN_DATA"]) / "last-update").exists()


def test_nothing_installed_and_offline_fails_cleanly(env):
    r = launch(env, ONLINE="0", OFFLINE="0")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "not installed yet" in r.stderr


@pytest.mark.parametrize("data", ["", "${CLAUDE_PLUGIN_DATA}"])
def test_unfilled_plugin_data_falls_back_to_xdg(env, tmp_path, data):
    r = launch(env, TOPOP_PLUGIN_DATA=data, XDG_DATA_HOME=str(tmp_path / "xdg"))
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "xdg" / "top-op-plugin" / "last-update").exists()


def test_source_override(env):
    launch(env, TOPOP_PLUGIN_SOURCE="https://example.invalid/x.tar.gz")
    assert calls(env)[-1] == "tool run --offline --from https://example.invalid/x.tar.gz topop mcp"


def test_pinned_uv_checksums_cover_every_target():
    text = LAUNCHER.read_text()
    for target in [
        "aarch64-apple-darwin", "x86_64-apple-darwin",
        "x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
        "x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl",
        "x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc",
    ]:  # fmt: skip
        line = next(ln for ln in text.splitlines() if ln.strip().startswith(target + ")"))
        digest = line.split("echo", 1)[1].split(";")[0].strip()
        assert len(digest) == 64 and int(digest, 16) >= 0
