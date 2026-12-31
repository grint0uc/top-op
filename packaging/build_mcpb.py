"""Build the Claude Desktop extension bundle (.mcpb) of top-op, and smoke-test it.

    uv run python packaging/build_mcpb.py            # stage + validate + pack (+ smoke)
    uv run python packaging/build_mcpb.py --no-smoke

The bundle is server type "uv": it ships the source (topop/, pyproject.toml, uv.lock) and no
dependencies; the host runs `uv run --directory <bundle> --no-dev --frozen topop mcp`, which
installs Python and the locked wheels (numpy, scipy, ...) on first start. Output:
dist/mcpb/top-op-<version>.mcpb. Needs `npx` (Node) for the official CLI, @anthropic-ai/mcpb.

The smoke test unpacks the built .mcpb, starts the server exactly as manifest.json says (with
${__dirname} and ${user_config.*} filled in) and checks the MCP handshake and tools/list.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = Path(__file__).resolve().parent / "mcpb"
OUT = ROOT / "dist" / "mcpb"
MCPB_CLI = "@anthropic-ai/mcpb@2.1.2"
# files next to manifest.json in the bundle; topop/ is copied without caches
FILES = ["pyproject.toml", "uv.lock", "README.md", "LICENSE", "COMMERCIAL-LICENSE.md", "PRICING.md"]
PACKAGE = "topop"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache")


def package_version() -> str:
    text = (ROOT / "topop" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if not m:
        raise SystemExit("no __version__ in topop/__init__.py")
    return m.group(1)


def semver(pep440: str) -> str:
    """0.4.0 -> 0.4.0, 0.4.0.dev0 -> 0.4.0-dev.0, 0.4.0rc1 -> 0.4.0-rc.1 (manifest needs semver)."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\.?(dev|a|b|rc|post)\.?(\d+))?", pep440)
    if not m:
        raise SystemExit(f"cannot turn version {pep440!r} into semver")
    core = ".".join(m.group(i) for i in (1, 2, 3))
    if m.group(4) is None:
        return core
    tag = {"a": "alpha", "b": "beta"}.get(m.group(4), m.group(4))
    return f"{core}-{tag}.{m.group(5)}"


def check_plugin_version(version: str) -> None:
    """The Claude Code plugin pins users to its version: keep it equal to the package's."""
    plugin = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    if plugin.get("version") != version:
        raise SystemExit(
            f"plugin/.claude-plugin/plugin.json version is {plugin.get('version')!r}, the package "
            f"is {version!r} (topop/__init__.py): bump them together"
        )


def npx(*args: str) -> None:
    exe = shutil.which("npx")
    if not exe:
        raise SystemExit("npx not found: install Node.js (the mcpb CLI is an npm package)")
    subprocess.run([exe, "-y", MCPB_CLI, *args], check=True)


def stage(dest: Path, version: str) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    manifest = json.loads((SRC / "manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = version
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(SRC / "icon.png", dest / "icon.png")
    for name in FILES:
        shutil.copy2(ROOT / name, dest / name)
    shutil.copytree(ROOT / PACKAGE, dest / PACKAGE, ignore=IGNORE)


def _launch_command(bundle: Path, data_dir: Path) -> tuple[list[str], dict[str, str]]:
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    cfg = manifest["server"]["mcp_config"]
    values = {
        "__dirname": str(bundle),
        "user_config.licence_key": "",
        "user_config.data_dir": str(data_dir),
        "user_config.viewer_port": os.environ.get("TOPOP_PORT") or "8000",
    }

    def fill(s: str) -> str:
        return re.sub(r"\$\{([^}]+)\}", lambda m: values[m.group(1)], s)

    cmd = [fill(cfg["command"]), *(fill(a) for a in cfg.get("args", []))]
    env = {**os.environ, **{k: fill(v) for k, v in cfg.get("env", {}).items()}}
    env.pop("VIRTUAL_ENV", None)  # `uv run` from a dev shell: the bundle has its own .venv
    return cmd, env


def handshake(cmd: list[str], env: dict[str, str], timeout: float, client: str) -> list[str]:
    """Start an MCP stdio server; initialize + tools/list. Returns the tool names."""
    print("smoke:", " ".join(cmd))
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True, bufsize=1
    )
    assert proc.stdin and proc.stdout

    def send(msg: dict) -> None:
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def reply(msg_id: int) -> dict:
        # the first start installs dependencies, so allow a long wait for the first answer
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                raise SystemExit(f"smoke: server exited (code {proc.poll()})")
            msg = json.loads(line)
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise SystemExit(f"smoke: {msg['error']}")
                return msg["result"]
        raise SystemExit("smoke: timed out")

    try:
        send({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": client, "version": "0"},
            },
        })  # fmt: skip
        init = reply(1)
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = [t["name"] for t in reply(2)["tools"]]
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
    info = init.get("serverInfo", {})
    print(f"smoke: {info.get('name')} {info.get('version')}, {len(tools)} tools, "
          f"{time.perf_counter() - t0:.1f} s")  # fmt: skip
    if not tools:
        raise SystemExit("smoke: the server lists no tools")
    return tools


def smoke(mcpb: Path, timeout: float) -> None:
    """Start the packed server as the manifest says; initialize + tools/list over stdio."""
    with tempfile.TemporaryDirectory(prefix="topop-mcpb-") as tmp:
        bundle = Path(tmp) / "bundle"
        with zipfile.ZipFile(mcpb) as z:
            z.extractall(bundle)
        cmd, env = _launch_command(bundle, Path(tmp) / "data")
        handshake(cmd, env, timeout, "topop-mcpb-smoke")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=OUT, help="output directory (default dist/mcpb)")
    ap.add_argument("--no-smoke", action="store_true", help="skip starting the packed server")
    ap.add_argument(
        "--smoke-timeout", type=float, default=900, help="seconds (first start installs)"
    )
    args = ap.parse_args(argv)

    version = semver(package_version())
    check_plugin_version(version)
    out = args.out.resolve()
    staging = out / "stage"
    stage(staging, version)
    npx("validate", str(staging / "manifest.json"))
    mcpb = out / f"top-op-{version}.mcpb"
    mcpb.unlink(missing_ok=True)
    npx("pack", str(staging), str(mcpb))
    print(f"built {mcpb.relative_to(ROOT) if mcpb.is_relative_to(ROOT) else mcpb} "
          f"({mcpb.stat().st_size / 1e6:.2f} MB)")  # fmt: skip
    if not args.no_smoke:
        smoke(mcpb, args.smoke_timeout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
