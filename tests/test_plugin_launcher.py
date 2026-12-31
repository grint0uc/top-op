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
LAUNCHER = ROOT / "plugin" / "scripts" / "topop-mcp.sh"
CONSTRAINTS = ROOT / "plugin" / "constraints.txt"
SH = os.environ.get("TOPOP_TEST_SH") or shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None or os.name == "nt", reason="needs a POSIX sh")

# stands in for uv: logs its argv; `tool install` writes a fake env (python + topop).
# FAIL=1: the install fails. PIN_FAILS=1: it fails with --constraints. BROKEN=1: `topop --help`
# runs but the env's Python cannot import the stack. The fake python logs its argv to $PYLOG.
FAKE_UV = """#!/bin/sh
echo "$*" >> "$LOG"
[ "${FAIL:-0}" = 1 ] && exit 1
case " $* " in *" --constraints "*) [ "${PIN_FAILS:-0}" = 1 ] && exit 1 ;; esac
mkdir -p "$UV_TOOL_BIN_DIR" "$UV_TOOL_DIR/topop/bin"
rc=0; [ "${BROKEN:-0}" = 1 ] && rc=1
cat > "$UV_TOOL_DIR/topop/bin/python" <<EOS
#!/bin/sh
echo "\\$*" >> "${PYLOG:-/dev/null}"
exit $rc
EOS
chmod +x "$UV_TOOL_DIR/topop/bin/python"
cat > "$UV_TOOL_BIN_DIR/topop" <<EOS
#!/bin/sh
[ "\\$1" = mcp ] && { echo SERVER; exit 0; }
exit 0
EOS
chmod +x "$UV_TOOL_BIN_DIR/topop"
"""

# stands in for curl's HEAD request: prints $ETAG as the archive's ETag (none if unset)
FAKE_CURL = """#!/bin/sh
printf 'HTTP/1.1 200 OK\\r\\n'
[ -n "${ETAG:-}" ] && printf 'ETag: "%s"\\r\\n' "$ETAG"
exit 0
"""


def executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def env(tmp_path):
    executable(tmp_path / "fakebin" / "curl", FAKE_CURL)
    return {
        "PATH": f"{tmp_path / 'fakebin'}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "TOPOP_UV": str(executable(tmp_path / "uv", FAKE_UV)),
        "TOPOP_PLUGIN_DATA": str(tmp_path / "data"),
        "TOPOP_PLUGIN_SOURCE": "https://example.invalid/top-op/main.tar.gz",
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


def refreshed(env, **extra) -> str:
    """Start with the daily refresh due; wait for the background refresh; return its log."""
    log = data(env) / "last-update.log"
    log.unlink(missing_ok=True)
    time.sleep(1.1)  # env ids start with the epoch second
    r = launch(env, **{"TOPOP_REFRESH_MINUTES": "0", **extra})
    assert r.stdout == "SERVER\n"  # started at once from the installed copy
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if log.exists() and "refresh done" in log.read_text():
            return log.read_text()
        time.sleep(0.05)
    raise AssertionError("background refresh did not finish")


def test_mcp_json_runs_the_launcher():
    cfg = json.loads((ROOT / "plugin" / ".mcp.json").read_text())["mcpServers"]["top-op"]
    assert cfg["command"] == "sh"
    assert cfg["args"] == ["${CLAUDE_PLUGIN_ROOT}/scripts/topop-mcp.sh"]
    assert cfg["env"]["TOPOP_LICENSE_KEY"] == "${user_config.licence_key}"
    assert cfg["env"]["TOPOP_PORT"] == "${user_config.viewer_port}"
    manifest = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["userConfig"]["viewer_port"]["default"] == "8000"
    mcpb = json.loads((ROOT / "packaging" / "mcpb" / "manifest.json").read_text())
    assert mcpb["server"]["mcp_config"]["env"]["TOPOP_PORT"] == "${user_config.viewer_port}"
    assert "viewer_port" in mcpb["user_config"]
    assert os.access(LAUNCHER, os.X_OK)
    assert b"\r" not in LAUNCHER.read_bytes()
    assert "plugin/scripts/* text eol=lf" in (ROOT / ".gitattributes").read_text()
    assert not (ROOT / "plugin" / "bin").exists()  # bin/ is a component claude.ai refuses


def test_first_start_installs_then_runs_the_installed_copy(env):
    r = launch(env, ETAG="v1")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "SERVER\n"  # stdout is the MCP channel: nothing else may reach it
    (install,) = calls(env)
    assert install == (
        "tool install --force --refresh-package topop --python 3.13 "
        f"--constraints {CONSTRAINTS} --from "
        "https://example.invalid/top-op/main.tar.gz topop"
    )
    e = data(env) / "envs" / current(env)
    assert (e / "bin" / "topop").exists()
    assert (e / "source").read_text() == env["TOPOP_PLUGIN_SOURCE"] + "\n"
    assert (e / "etag").read_text() == "\n"  # a first start does not wait for a HEAD request
    assert "first start" in r.stderr


def test_later_starts_need_no_uv(env):
    launch(env)
    r = launch(env, TOPOP_UV="/nonexistent/uv", PATH="/usr/bin:/bin")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "SERVER\n"
    assert len(calls(env)) == 1


def test_refresh_runs_at_most_once_per_interval(env):
    for _ in range(4):
        launch(env)
    assert len(calls(env)) == 1


def test_refresh_switches_after_it_works(env):
    launch(env)
    old = current(env)
    assert "updated top-op" in refreshed(env)
    assert current(env) != old
    assert (data(env) / "previous").read_text().strip() == old
    assert launch(env).stdout == "SERVER\n"


def test_refresh_skips_an_unchanged_archive(env):
    launch(env, ETAG="v1")
    assert "updated" in refreshed(env, ETAG="v1")  # the first start did not know the ETag
    old = current(env)
    n = len(calls(env))
    assert "up to date" in refreshed(env, ETAG="v1")
    assert current(env) == old and len(calls(env)) == n
    assert "updated top-op" in refreshed(env, ETAG="v2")
    assert current(env) != old


@pytest.mark.parametrize("bad", [{"FAIL": "1"}, {"BROKEN": "1"}])
def test_failed_or_broken_refresh_keeps_the_working_copy(env, bad):
    launch(env)
    old = current(env)
    assert "update failed" in refreshed(env, **bad)
    assert current(env) == old
    assert sorted(p.name for p in (data(env) / "envs").iterdir()) == [old]
    assert launch(env).stdout == "SERVER\n"


def test_changed_source_installs_in_the_background_for_the_next_start(env):
    launch(env)
    old = current(env)
    v9 = "https://example.invalid/top-op/v9.tar.gz"
    log = refreshed(env, TOPOP_PLUGIN_SOURCE=v9, TOPOP_REFRESH_MINUTES="9999")
    assert "updated top-op" in log
    assert current(env) != old
    assert "v9.tar.gz" in (data(env) / "envs" / current(env) / "source").read_text()
    n = len(calls(env))
    assert launch(env, TOPOP_PLUGIN_SOURCE=v9).stdout == "SERVER\n"
    assert len(calls(env)) == n  # nothing left to do


def test_same_etag_but_new_source_still_installs(env):
    launch(env, ETAG="v1")
    old = current(env)
    v9 = "https://example.invalid/top-op/v9.tar.gz"
    assert "updated" in refreshed(env, ETAG="v1", TOPOP_PLUGIN_SOURCE=v9)
    assert current(env) != old


def test_changed_source_offline_keeps_the_installed_copy(env):
    launch(env)
    old = current(env)
    assert "update failed" in refreshed(env, TOPOP_PLUGIN_SOURCE="https://x.invalid/v9", FAIL="1")
    assert current(env) == old


def test_users_uv_settings_cannot_block_the_python_download(env):
    r = lib(env, "export UV_PYTHON=3.11 UV_PYTHON_DOWNLOADS=never UV_OFFLINE=1; use_uv; "
            'echo "${UV_PYTHON:-}|$UV_PYTHON_DOWNLOADS|${UV_OFFLINE:-}"')  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "|automatic|"


def test_broken_install_is_repaired(env):
    launch(env)
    old = current(env)
    (data(env) / "envs" / old / "tools" / "topop" / "bin" / "python").unlink()  # Python gone
    r = launch(env)
    assert r.stdout == "SERVER\n"
    assert "broken" in r.stderr
    assert current(env) != old


def test_broken_install_offline_falls_back_to_previous(env):
    launch(env)
    first = current(env)
    refreshed(env)
    (data(env) / "envs" / current(env) / "tools" / "topop" / "bin" / "python").unlink()
    r = launch(env, FAIL="1")
    assert r.stdout == "SERVER\n"
    assert "previous copy" in r.stderr
    assert (data(env) / "previous").read_text().strip() == first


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
    d = data(env)
    live, dead = d / f".uv-0.11.32.{os.getpid()}", d / ".uv-0.11.32.999999999"
    live.mkdir(parents=True)
    dead.mkdir()
    digest = sha256(uv_archive.read_bytes()).hexdigest()
    r = lib(env, install_uv_script(uv_archive, digest))
    assert r.returncode == 0, r.stderr
    uv = Path(r.stdout.strip())  # own_uv's answer is the only stdout
    assert uv == d / "uv-0.11.32" / "uv"
    assert subprocess.run([uv], capture_output=True, text=True, check=True).stdout == "fake-uv\n"
    # its own temp dir and a dead session's are gone; a running session's download is kept
    assert sorted(p.name for p in d.glob(".uv-*")) == [live.name]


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


def test_users_uv_still_gets_a_python_of_its_own(env):
    r = lib(
        env, 'use_uv; echo "$UV|$UV_PYTHON_INSTALL_DIR|$UV_PYTHON_PREFERENCE|${UV_CACHE_DIR:-}"'
    )
    assert r.returncode == 0, r.stderr
    d = data(env)
    assert r.stdout.strip() == f"{env['TOPOP_UV']}|{d}/python|only-managed|"


def test_prune_retires_then_deletes_after_two_days(env):
    envs = data(env) / "envs"
    for i in ["a", "b", "c", "d"]:
        (envs / i).mkdir(parents=True)
    (data(env) / "current").write_text("c\n")
    (data(env) / "previous").write_text("b\n")
    (envs / "b" / "retired").write_text("1\n")  # was retired once, now previous again
    (envs / "d" / "retired").write_text(f"{int(time.time()) - 3 * 86400}\n")
    r = lib(env, "prune_envs")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in envs.iterdir()) == ["a", "b", "c"]
    assert (envs / "a" / "retired").exists()  # stamped now, deleted two days from now
    assert not (envs / "b" / "retired").exists()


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


def test_install_checks_that_the_mcp_stack_imports(env, tmp_path):
    pylog = tmp_path / "pylog"
    r = launch(env, PYLOG=str(pylog))
    assert r.stdout == "SERVER\n", r.stderr
    assert pylog.read_text().split() == ["-c", "import", "numpy,", "scipy,", "trimesh,",
                                         "topop.mcp_server"]  # fmt: skip


def test_first_install_with_broken_imports_is_not_used(env):
    r = launch(env, BROKEN="1")
    assert r.returncode == 1 and r.stdout == ""
    assert not (data(env) / "current").exists()


def test_pinned_install_failure_falls_back_to_the_newest_versions(env):
    r = launch(env, PIN_FAILS="1")
    assert r.stdout == "SERVER\n", r.stderr
    pinned, newest = calls(env)
    assert "--constraints" in pinned and "--constraints" not in newest
    assert "trying the newest" in r.stderr


def test_without_a_constraints_file_installs_unpinned(env, tmp_path):
    r = launch(env, TOPOP_PLUGIN_CONSTRAINTS=str(tmp_path / "none.txt"))
    assert r.stdout == "SERVER\n", r.stderr
    assert "--constraints" not in calls(env)[0]


def test_constraints_match_uv_lock():
    """plugin/constraints.txt is `uv export` of uv.lock: regenerate it after `uv lock`."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("needs uv")
    cmd = CONSTRAINTS.read_text().splitlines()[1].strip("# ").split()
    assert cmd[:2] == ["uv", "export"] and "--no-dev" in cmd and "--no-emit-project" in cmd
    # CI sets UV_LOCKED=1, which uv refuses together with the --frozen of the command
    clean = {k: v for k, v in os.environ.items() if k not in ("UV_LOCKED", "UV_FROZEN")}
    out = subprocess.run(
        [uv, *cmd[1:-2], "--no-header", "-q"],
        cwd=ROOT,
        env=clean,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    body = "".join(ln + "\n" for ln in CONSTRAINTS.read_text().splitlines()[2:])
    assert body == out, "plugin/constraints.txt is stale: run the command on its line 2"
