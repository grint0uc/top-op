# Distribution as an AI plugin

top-op ships as an MCP server (`topop mcp`, stdio). Three ways in:

| for | what | where |
|---|---|---|
| Claude Desktop | extension bundle `top-op-<version>.mcpb` (double-click to install) | built here, attached to each GitHub release |
| Claude Code | plugin + marketplace in this repo | `plugin/`, `.claude-plugin/marketplace.json` |
| any MCP client | `uvx --from git+https://github.com/grint0uc/top-op topop mcp` | the client's MCP config |

| file | what |
|---|---|
| `mcpb/manifest.json` | the bundle's manifest (MCPB manifest 0.4). `version` is overwritten at build time from `topop/__init__.py` (PEP 440 turned into semver: `0.4.0.dev0` → `0.4.0-dev.0`) |
| `mcpb/icon.png` | 512×512 icon (written by `make_icon.py`) |
| `build_mcpb.py` | stage → `mcpb validate` → `mcpb pack` → smoke test, into `dist/mcpb/` |
| `make_icon.py`, `icon.svg` | the icon design; writes `mcpb/icon.png` and `plugin/.claude-plugin/icon.png` (Pillow only) |

## Claude Desktop extension (.mcpb)

```sh
make mcpb        # = uv run python packaging/build_mcpb.py  (needs Node for npx @anthropic-ai/mcpb@2.1.2)
```

The bundle uses server type `uv`: it contains the source (`topop/`, `pyproject.toml`, `uv.lock`, the
licence files) and no dependencies, about 0.8 MB. Claude Desktop starts it with

    uv run --directory ${__dirname} --no-dev --frozen topop mcp

so uv installs a Python ≥ 3.12 and the locked wheels (numpy, scipy, pyamg, trimesh, ...) into the
bundle's own `.venv` on first start. That is the only bundle type that handles compiled
dependencies without shipping a build per platform; the `python` type cannot bundle numpy/scipy
portably and a frozen `binary` would be hundreds of MB per OS. Trade-offs:

- the first start needs the network and takes a few minutes (59 packages, about 360 MB installed,
  measured on Linux);
- the mcpb spec says the host manages uv for this server type, but whether Claude Desktop puts a
  `uv` binary on PATH itself, and from which version, is not documented: users without uv may need
  to install it (https://docs.astral.sh/uv/);
- STEP import (`cadquery-ocp`, the `step` extra) is not included; STL/OBJ/3MF work.

Settings shown in Claude Desktop (`user_config`): an optional commercial licence key
(→ `TOPOP_LICENSE_KEY`; when empty the key stored by `topop license activate` still applies) and
the data folder (→ `TOPOP_DATA_DIR`, default `~/.cache/topop`, the same as the CLI and
`topop serve`).

The smoke test unpacks the built `.mcpb`, starts the server with the manifest's own command (with
`${__dirname}` and the settings filled in), and checks `initialize` and `tools/list`. CI
(`.github/workflows/extension.yml`) runs it on Linux, macOS and Windows and uploads the bundle;
`release.yml` attaches it to the release. The bundle is not signed (`mcpb sign` needs a
code-signing certificate); Claude Desktop installs unsigned bundles after a warning.

The Claude Directory no longer accepts `.mcpb` submissions; for the directory, the Claude Code
plugin is the route.

## Claude Code plugin

```
/plugin marketplace add grint0uc/top-op
/plugin install top-op@top-op
```

`plugin/.mcp.json` runs `sh ${CLAUDE_PLUGIN_ROOT}/scripts/topop-mcp.sh`: uv from PATH, else a pinned
uv (sha256 per target in the script) downloaded into `${CLAUDE_PLUGIN_DATA}`; it
`uv tool install`s top-op (with a uv-managed Python in `python/`) from the GitHub source archive
into `envs/<epoch>.<pid>/` there, points `current` at it once `topop --help` runs, and execs
`envs/<current>/bin/topop mcp`. A background refresh (at most once a day, `TOPOP_REFRESH_MINUTES`)
installs a new env the same way when the archive's ETag changed and keeps the previous one; other
envs are deleted two days after they were retired. A changed `SRC` (a plugin update pinning a new
tag) starts that refresh at once; the start after it runs the new tag. `python packaging/smoke_plugin.py` runs it on a fresh profile with uv hidden from PATH,
including a forced refresh. The
skill in `plugin/skills/topology-optimization/` teaches the workflow, and `userConfig.licence_key`
fills `TOPOP_LICENSE_KEY`. `make plugin` validates both manifests (`claude plugin validate`, strict,
with the plugin directory's checks).

## Releasing

In the release commit, together with `__version__`/`RELEASE_DATE`/CHANGELOG:

1. set `version` in `plugin/.claude-plugin/plugin.json` to the semver of the package version
   (`build_mcpb.py` fails otherwise; the plugin's version is what makes Claude Code offer users the
   update);
2. pin `SRC` in `plugin/scripts/topop-mcp.sh` to the tag's archive
   (`https://github.com/grint0uc/top-op/archive/refs/tags/v0.4.0.tar.gz`) so plugin users run the
   released code;
   `release.yml` warns when it does not. The tag does not exist until you push it, so push the tag
   right after the commit reaches `main`; plugin installs in between fail to start the server.
