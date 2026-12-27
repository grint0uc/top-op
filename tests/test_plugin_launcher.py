import json
import os
import shutil
import stat
import subprocess
import tarfile
import time
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "plugin" / "bin" / "topop-mcp.sh"
SH = os.environ.get("TOPOP_TEST_SH") or shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None or os.name == "nt", reason="needs a POSIX sh")

# stands in for uv: logs its argv; `tool install` writes a fake topop into UV_TOOL_BIN_DIR.
# FAIL=1: the install fails. BROKEN=1: the installed topop fails its `--help` check.
FAKE_UV = """#!/bin/sh
echo "$*" >> "$LOG"
[ "${FAIL:-0}" = 1 ] && exit 1
mkdir -p "$UV_TOOL_BIN_DIR"
rc=0; [ "${BROKEN:-0}" = 1 ] && rc=1
cat > "$UV_TOOL_BIN_DIR/topop" <<EOS
#!/bin/sh
[ "\\$1" = mcp ] && { echo SERVER; exit 0; }
exit $rc
EOS
chmod +x "$UV_TOOL_BIN_DIR/topop"
"""


def executable(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def env(tmp_path):
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "TOPOP_UV": str(executable(tmp_path / "uv", FAKE_UV)),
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


def data(env) -> Path:
    return Path(env["TOPOP_PLUGIN_DATA"])


def current(env) -> str:
    return (data(env) / "current").read_text().strip()


def wait_refresh(env, n_calls: int):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if len(calls(env)) >= n_calls and not (data(env) / "refresh.lock").exists():
            return
        time.sleep(0.05)
    raise AssertionError("background refresh did not finish")


def test_mcp_json_runs_the_launcher():
    cfg = json.loads((ROOT / "plugin" / ".mcp.json").read_text())["mcpServers"]["top-op"]
    assert cfg["command"] == "sh"
    assert cfg["args"] == ["${CLAUDE_PLUGIN_ROOT}/bin/topop-mcp.sh"]
    assert cfg["env"]["TOPOP_LICENSE_KEY"] == "${user_config.licence_key}"
    assert os.access(LAUNCHER, os.X_OK)
    assert b"\r" not in LAUNCHER.read_bytes()
    assert "eol=lf" in (ROOT / ".gitattributes").read_text()  # Windows checkouts keep LF


def test_first_start_installs_then_runs_the_installed_copy(env):
    r = launch(env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "SERVER\n"  # stdout is the MCP channel: nothing else may reach it
    (install,) = calls(env)
    assert install.startswith("tool install --force --refresh-package topop --from https://")
    assert install.endswith(" topop")
    assert (data(env) / "envs" / current(env) / "bin" / "topop").exists()
    assert (data(env) / "last-attempt").exists()
    assert "first start" in r.stderr


def test_later_starts_need_no_uv(env):
    launch(env)
    r = launch(env, TOPOP_UV="/nonexistent/uv", PATH="/usr/bin:/bin")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "SERVER\n"
    assert len(calls(env)) == 1


def test_daily_refresh_switches_after_it_works(env):
    launch(env)
    old = current(env)
    time.sleep(1.1)  # env ids start with the epoch second
    r = launch(env, TOPOP_REFRESH_MINUTES="0")
    assert r.stdout == "SERVER\n"  # started from the old copy, refresh in the background
    wait_refresh(env, 2)
    assert current(env) != old
    assert (data(env) / "previous").read_text().strip() == old
    assert launch(env).stdout == "SERVER\n"


@pytest.mark.parametrize("bad", [{"FAIL": "1"}, {"BROKEN": "1"}])
def test_failed_or_broken_refresh_keeps_the_working_copy(env, bad):
    launch(env)
    old = current(env)
    r = launch(env, TOPOP_REFRESH_MINUTES="0", **bad)
    assert r.stdout == "SERVER\n"
    wait_refresh(env, 2)
    assert current(env) == old
    assert sorted(p.name for p in (data(env) / "envs").iterdir()) == [old]
    assert launch(env).stdout == "SERVER\n"


def test_refresh_runs_at_most_once_per_interval(env):
    launch(env)
    for _ in range(3):
        launch(env)
    assert len(calls(env)) == 1


def test_first_start_without_network_fails_cleanly(env):
    r = launch(env, FAIL="1")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "could not install top-op" in r.stderr
    assert not (data(env) / "current").exists()
    assert list((data(env) / "envs").iterdir()) == []


@pytest.mark.parametrize("unfilled", ["", "${CLAUDE_PLUGIN_DATA}"])
def test_unfilled_plugin_data_falls_back_to_xdg(env, tmp_path, unfilled):
    r = launch(env, TOPOP_PLUGIN_DATA=unfilled, XDG_DATA_HOME=str(tmp_path / "xdg"))
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "xdg" / "top-op-plugin" / "current").exists()


def test_source_override(env):
    launch(env, TOPOP_PLUGIN_SOURCE="https://example.invalid/x.tar.gz")
    assert "--from https://example.invalid/x.tar.gz topop" in calls(env)[0]


def lib(env, script: str):
    """Run `script` after sourcing the launcher's functions."""
    return subprocess.run(
        [SH, "-c", f'set -eu; TOPOP_LAUNCHER_LIB=1; . "{LAUNCHER}"; {script}'],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.fixture
def uv_archive(tmp_path):
    src = tmp_path / "uvsrc" / "uv-x86_64-unknown-linux-gnu"
    src.mkdir(parents=True)
    executable(src / "uv", "#!/bin/sh\necho fake-uv\n")
    arc = tmp_path / "uv.tar.gz"
    with tarfile.open(arc, "w:gz") as t:
        t.add(src, arcname=src.name)
    return arc


def install_uv_script(arc: Path, digest: str) -> str:
    return (
        'uv_target() { echo "x86_64-unknown-linux-gnu tar.gz"; }; '
        f'uv_sha256() {{ echo {digest}; }}; fetch() {{ cp "{arc}" "$2"; }}; '
        'mkdir -p "$data"; (install_uv); own_uv'
    )


def test_install_uv_checks_unpacks_and_cleans_up(env, uv_archive):
    digest = sha256(uv_archive.read_bytes()).hexdigest()
    r = lib(env, install_uv_script(uv_archive, digest))
    assert r.returncode == 0, r.stderr
    uv = Path(r.stdout.strip())  # own_uv's answer is the only stdout
    assert uv == data(env) / "uv-0.11.32" / "uv"
    assert subprocess.run([uv], capture_output=True, text=True, check=True).stdout == "fake-uv\n"
    assert not list(data(env).glob(".uv-*"))


def test_install_uv_rejects_a_bad_checksum(env, uv_archive):
    r = lib(env, install_uv_script(uv_archive, "0" * 64))
    assert r.returncode != 0
    assert "checksum" in r.stderr
    assert not (data(env) / "uv-0.11.32").exists()
    assert not list(data(env).glob(".uv-*"))


def test_own_uv_keeps_python_and_cache_in_the_plugin_folder(env, uv_archive):
    digest = sha256(uv_archive.read_bytes()).hexdigest()
    env = {k: v for k, v in env.items() if k != "TOPOP_UV"}
    env["PATH"] = "/usr/bin:/bin"
    if shutil.which("uv", path=env["PATH"]):
        pytest.skip("uv in /usr/bin")
    r = lib(env, install_uv_script(uv_archive, digest) + ' >/dev/null; use_uv; '
            'echo "$UV|$UV_CACHE_DIR|$UV_PYTHON_INSTALL_DIR|$UV_PYTHON_PREFERENCE"')  # fmt: skip
    assert r.returncode == 0, r.stderr
    d = data(env)
    assert r.stdout.strip() == f"{d}/uv-0.11.32/uv|{d}/cache|{d}/python|only-managed"


def test_prune_keeps_current_previous_and_recent(env):
    envs = data(env) / "envs"
    t = int(time.time())
    ids = [f"{t - 5 * 86400}.1", f"{t - 4 * 86400}.2", f"{t - 3 * 86400}.3", f"{t - 60}.4", "odd"]
    for i in ids:
        (envs / i).mkdir(parents=True)
    (data(env) / "current").write_text(ids[2] + "\n")
    (data(env) / "previous").write_text(ids[1] + "\n")
    r = lib(env, "prune_envs")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in envs.iterdir()) == sorted(ids[1:])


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
        assert len(digest) == 64
        int(digest, 16)
