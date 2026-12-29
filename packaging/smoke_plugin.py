"""Start the Claude Code plugin's MCP server exactly as plugin/.mcp.json says, on a clean profile.

    python packaging/smoke_plugin.py                  # fresh HOME, uv hidden from PATH
    python packaging/smoke_plugin.py --keep-uv        # use uv from PATH if there is one
    python packaging/smoke_plugin.py --source <url>   # TOPOP_PLUGIN_SOURCE (default: main archive)

Fills ${CLAUDE_PLUGIN_ROOT}, ${CLAUDE_PLUGIN_DATA} and ${user_config.*} like Claude Code does,
then checks the MCP handshake and tools/list three times: the first start bootstraps uv, Python and
the packages; the second runs the installed copy; the third has its daily refresh forced, which
must install a new copy in the background and switch to it. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from build_mcpb import handshake

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"


def without_uv(path: str) -> str:
    keep = [d for d in path.split(os.pathsep) if d and not (
        shutil.which("uv", path=d) or shutil.which("uvx", path=d))]  # fmt: skip
    return os.pathsep.join(keep)


def launch(home: Path, data: Path, keep_uv: bool, source: str | None) -> tuple[list[str], dict]:
    cfg = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["top-op"]
    subs = {"CLAUDE_PLUGIN_ROOT": str(PLUGIN), "CLAUDE_PLUGIN_DATA": str(data)}

    def fill(s: str) -> str:
        s = re.sub(r"\$\{user_config\.[^}]+\}", "", s)
        return re.sub(r"\$\{(CLAUDE_PLUGIN_ROOT|CLAUDE_PLUGIN_DATA)\}", lambda m: subs[m[1]], s)

    cmd = [fill(cfg["command"]), *(fill(a) for a in cfg.get("args", []))]
    # drop uv's dir/cache overrides; keep TLS settings (a proxy's CA may need them)
    tls = ("UV_NATIVE_TLS", "UV_SYSTEM_CERTS")
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith(("UV_", "VIRTUAL_ENV")) and k not in tls)}  # fmt: skip
    env.update({"HOME": str(home), "USERPROFILE": str(home), "XDG_CACHE_HOME": str(home / ".cache"),
                "XDG_DATA_HOME": str(home / ".local" / "share"), "TOPOP_NO_BROWSER": "1",
                "TOPOP_DATA_DIR": str(home / "topop-data")})  # fmt: skip
    if not keep_uv:
        env["PATH"] = without_uv(env.get("PATH", ""))
    if source:
        env["TOPOP_PLUGIN_SOURCE"] = source
    env.update({k: fill(v) for k, v in cfg.get("env", {}).items()})
    return cmd, env


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--keep-uv", action="store_true", help="do not hide uv on PATH")
    ap.add_argument("--source", help="TOPOP_PLUGIN_SOURCE for the launcher")
    ap.add_argument("--timeout", type=float, default=1200, help="seconds for the first start")
    args = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="topop-plugin-") as tmp:
        home, data = Path(tmp) / "home", Path(tmp) / "plugin-data"
        home.mkdir()
        cmd, env = launch(home, data, args.keep_uv, args.source)
        if not args.keep_uv and shutil.which("uv", path=env["PATH"]):
            raise SystemExit("smoke: uv is still on PATH")
        first = handshake(cmd, env, args.timeout, "topop-plugin-smoke")
        t0 = time.perf_counter()
        second = handshake(cmd, env, 120, "topop-plugin-smoke")
        print(f"smoke: second start {time.perf_counter() - t0:.1f} s")
        if sorted(first) != sorted(second):
            raise SystemExit("smoke: the second start lists different tools")
        if not args.keep_uv and not any(data.glob("uv-*/uv*")):
            raise SystemExit("smoke: the launcher did not install its own uv")
        old = (data / "current").read_text().strip()
        (data / "envs" / old / "etag").unlink()  # else an unchanged archive is not reinstalled
        time.sleep(1.1)  # env ids start with the epoch second
        handshake(cmd, {**env, "TOPOP_REFRESH_MINUTES": "0"}, 120, "topop-plugin-smoke")
        deadline = time.monotonic() + args.timeout
        while (data / "refresh.lock").exists() or (data / "current").read_text().strip() == old:
            if time.monotonic() > deadline:
                log = (data / "last-update.log").read_text(errors="replace")[-2000:]
                raise SystemExit(f"smoke: the background refresh did not switch\n{log}")
            time.sleep(1)
        handshake(cmd, env, 120, "topop-plugin-smoke")
        print("smoke: background refresh switched to a new copy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
