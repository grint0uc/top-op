# top-op

[![CI](https://github.com/grint0uc/top-op/actions/workflows/ci.yml/badge.svg)](https://github.com/grint0uc/top-op/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial](https://img.shields.io/badge/license-PolyForm%20Noncommercial-orange.svg)](LICENSE)

top-op is a 3D topology optimizer for your own parts, driven by an AI assistant. You give Claude (or
another MCP client) an STL, 3MF or OBJ file (STEP too, with the optional `step` extra) and say
where the part is held, where it is pushed and how much material to keep. The assistant sets up the study and runs it on your computer. You get back a
lighter shape that carries the same loads, as an STL you can print or bring back into CAD.

The AI does the work through top-op's MCP tools. You don't fill in forms. What you see is a small
**viewer in your browser** that shows your part with numbered entities, so you and the AI can point
at the same thing:

| label | what | example |
|---|---|---|
| **S1, S2, ...** | surfaces of your part: flat faces, cylinders (holes, bosses), other patches. Same numbers every time for the same file | "S1 is bolted to the floor" |
| **B1, B2, ...** | bodies: B1 is your part, B2 and up are keep-in (always solid) and keep-out (always empty) zones | "remove B2" |
| **L1, ...** / **F1, ...** | the loads and supports (fixtures) the AI created, drawn as arrows and pins | "make L1 200 N" |
| **R1, R2, ...** | regions of the optimized result: members (with length and thickness), plates (size and wall thickness) and the nodes where they meet | "R3 looks too thin, keep it and thicken it" |

Click an entity (or its number) to select it. The AI reads what you selected, so "this face" means
the one you clicked. The optimizer is voxel SIMP (the textbook density method) on the CPU. Everything
runs locally: no account, no cloud, and your parts never leave your computer.

## Install

top-op is an MCP server (`topop mcp`, stdio). Pick the line for your client.

### Claude Desktop (macOS, Windows): extension

Double-click `top-op-<version>.mcpb`, or use **Settings > Extensions > Advanced settings > Install
Extension**. The `.mcpb` file is attached to each GitHub release, starting with the first release
after v0.3.0. Until then, build it with `make mcpb` (writes `dist/mcpb/top-op-<version>.mcpb`) or
download the `top-op-mcpb` artifact from a run of the **Claude extension** workflow in GitHub
Actions.

- The extension holds only top-op's source code (under 1 MB). On first start, `uv` installs Python
  and the numeric packages (numpy, scipy and others, about 360 MB installed). That needs the network
  and can take a few minutes.
- Claude Desktop may not ship `uv`. If the extension does not start, install
  [uv](https://docs.astral.sh/uv/) and restart Claude Desktop.
- Settings: an optional commercial licence key, and the data folder (default `~/.cache/topop`).
- STEP import is not included in the extension. Export an STL, OBJ or 3MF from your CAD.
- The bundle is not code-signed, so Claude Desktop warns before installing it.

### Claude Code: plugin

```
/plugin marketplace add grint0uc/top-op
/plugin install top-op@top-op
```

On Claude Code 2.1.275 or later, this works in one step:
`/plugin install top-op --marketplace grint0uc/top-op`.

The plugin brings the MCP server and a `topology-optimization` skill that teaches Claude the
workflow. You need nothing else installed: the plugin's launcher (`plugin/scripts/topop-mcp.sh`) uses
[uv](https://docs.astral.sh/uv/) if you have it, otherwise downloads a pinned, checksum-verified uv
into the plugin's data folder, then installs top-op from the GitHub source archive (no git) with
its own Python and numpy/scipy (about 600 MB, once). Later starts run the installed copy with no
network; updates install in the background at most once a day. If Claude Code gives
up waiting on the first start, reconnect the server in `/mcp`. On Windows the plugin needs `sh` on
PATH: Git for Windows with `C:\Program Files\Git\bin` added to PATH (its default install adds only
`Git\cmd`); otherwise register the server directly as below. The numbered viewer opens in your browser (see [The viewer](#the-viewer)).

Without the plugin, register the server directly:

```
claude mcp add top-op -- uvx --from git+https://github.com/grint0uc/top-op topop mcp
```

### Other MCP clients: uvx

Any client that starts stdio MCP servers can run top-op with uv. This is the shape for Claude
Desktop's `claude_desktop_config.json`, Cursor's `mcp.json` and most others:

```json
{"mcpServers": {"top-op": {"command": "uvx",
  "args": ["--from", "git+https://github.com/grint0uc/top-op", "topop", "mcp"]}}}
```

VS Code (`.vscode/mcp.json`):

```json
{"servers": {"top-op": {"type": "stdio", "command": "uvx",
  "args": ["--from", "git+https://github.com/grint0uc/top-op", "topop", "mcp"]}}}
```

Optional environment variables: `TOPOP_LICENSE_KEY` (a commercial key) and `TOPOP_DATA_DIR` (where
projects are kept; default `~/.cache/topop`). For STEP import, use
`"--from", "topop[step] @ git+https://github.com/grint0uc/top-op"` (adds the OpenCascade kernel,
about 1 GB installed, mostly OpenCascade and vtk). Pin a release by appending `@vX.Y.Z` to the git URL.

Only the `uvx` command itself has been run while writing this. The client config snippets follow
each client's documented format and have not been tried in each client.

### The viewer

When Claude calls `show_model`, the MCP server starts the viewer itself on `127.0.0.1:8000` (unless
the same top-op, with the same data folder, already answers there; if another program holds the
port it takes the next free one) and opens `http://127.0.0.1:8000/viewer?project=<id>` in your
default browser, once per project. This works
the same in Claude Desktop, Claude Code and any other MCP client, and nobody needs to run
`topop serve` (it still works). `show_model` also returns the full numbered list as text. Clicks in
the viewer are saved where Claude's `get_selection` reads them: after clicking, write "use my
selection" in the chat.

Set `TOPOP_NO_BROWSER=1` to stop the automatic browser open, and `TOPOP_PORT` (the **Viewer port**
setting in the plugin and the extension) to change the first port tried.

## A 60-second example

The labels below are real: they are what top-op numbers `examples/bracket.stl` (an L-bracket: a
base plate with four bolt holes and an upright wall with one Ø12 hole).

> **You:** Optimize examples/bracket.stl (absolute path). Keep 30 %.
>
> **Claude** (calls `load_mesh`, `create_project`, `show_model`; the viewer opens with S1-S13): The
> bracket has 13 surfaces. S1 is the underside of the plate, S3 the outer face of the wall, S9 the
> Ø12 hole in the wall, S10-S13 the four Ø6 bolt holes. Where is it held, and where is it pushed?
>
> **You:** *(clicks S1 in the viewer)* This is bolted down. Push the outer wall face in +X with 100 N.
>
> **Claude** (calls `get_selection`, then `add_support(target="S1")` and
> `add_load(target="S3", force=[100,0,0])`): F1 clamps S1 (746 grid nodes); L1 pushes S3 in +X with
> 100 N (568 nodes). Shall I run a quick coarse study first?
>
> **You:** Yes.
>
> **Claude** (calls `voxel_stats`, `run(max_iter=30)`, `show_model(run_id=...)`): Done in about
> 7 s at 30 elements along the longest side. The result splits into 9 members (R1-R9) and 4 nodes
> (R10-R13). R1 and R2 are the longest members, 43.7 long and about 6.3 thick; R7 is the thickest,
> 10.7, and joins six other regions.
>
> **You:** Keep R1 as it is and run finer, then export it.
>
> **Claude** (calls `thicken_region("R1")`, `set_grid`, `run`, `export_stl`): ...

Other things to say: "fix the four bolt holes instead", "the slot B2 must stay empty", "make it
mirror-symmetric", "limit von Mises to 150 MPa", "it will be printed upright along +Z", "turn the
result into round struts". The [user guide](docs/USER_GUIDE.md) walks through a full study.

## Documentation

- [User guide](docs/USER_GUIDE.md): the conversation from first prompt to exported STL, how to use
  the viewer, what to ask for, reading results, exporting to CAD and slicers, licence keys.
- [Troubleshooting](docs/TROUBLESHOOTING.md): installing, the viewer, and every engine message.
- [Validation](docs/VALIDATION.md): how accurate the numbers are, checked against beam theory, the
  classic 88-line SIMP code and independent implementations, with the known limitations.
- [Pricing](PRICING.md) and the [commercial licence terms](COMMERCIAL-LICENSE.md).
- For developers and agents: [AGENT.md](docs/AGENT.md) (MCP tools, labels, selections, pitfalls),
  [STRESS.md](docs/STRESS.md), [PERF.md](docs/PERF.md), [PLAN.md](docs/PLAN.md) (design),
  [packaging/README.md](packaging/README.md) (extension and plugin builds),
  [LICENSING_OPS.md](docs/LICENSING_OPS.md) (issuing keys, maintainer only).

## Try it in your browser

`lite/` holds **top-op lite**, a single-page version that runs entirely in the browser (no install,
no server, no AI): STL import, click-to-select faces for supports and loads, keep-in / keep-out
boxes, a SIMP solver in a Web Worker and STL export. It is limited to about 40 000 elements and has
none of the advanced options below. Open it at <https://claude.ai/artifact/52bTh6bZ9fuH14dxokNY3J>.

## Power users: CLI and REST

The same engine has a command line for scripted runs and a local REST API. You need
[uv](https://docs.astral.sh/uv/) (it fetches Python 3.12+ by itself). The test suite runs on Linux
in CI; the extension's start-up smoke test also runs on macOS and Windows.

```
uv tool install "git+https://github.com/grint0uc/top-op"          # puts `topop` on your PATH
uv tool install "topop[step] @ git+https://github.com/grint0uc/top-op"   # with STEP import
pipx install "git+https://github.com/grint0uc/top-op"
```

From a clone (macOS / Linux; on Windows install uv with
`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`):

```
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/grint0uc/top-op
cd top-op
uv sync                       # uv sync --extra step for STEP import
uv run topop mcp              # the MCP server, for: claude mcp add top-op -- uv run --directory "$PWD" topop mcp
```

Optional extras: `step` (STEP import through OpenCascade, about 1 GB installed) and `accel` (Embree ray
casting).

### Headless CLI

```
uv run topop describe examples/bracket.stl                    # bbox + facet table (planes, cylinders/holes)
uv run topop describe examples/bracket.stl --png bracket.png  # plus a preview render
uv run topop run examples/cantilever.json --max-iter 3 --out out/cantilever   # smoke test, ~2 s
uv run topop run examples/bracket.json --out out/bracket      # 34 iterations, ~10 s on 4 cores
uv run topop run examples/bracket.json --symmetry y --material PLA --out out/sym   # mirror-symmetric, safety factor
uv run topop run examples/cantilever.json --stress-limit 0.1 --out out/s   # stress-constrained (MMA)
uv run topop run bracket --out out/sample                     # a built-in sample (topop samples lists them)
uv run topop struts out/bracket                               # turn the result into round struts
```

A case file is the project JSON with meshes given as file `path`s; see `examples/bracket.json`
(facet support, normal-query load, keep-out slot) and [examples/README.md](examples/README.md).
`topop run` writes `result.stl`, `result.png`, `result.vti`, `density.npz` and `run.json` (which
re-runs as a case). Exit codes: 0 done, 1 failed, 2 invalid case or arguments, 3 out of memory.
Overrides: `--max-iter`, `--resolution`, `--threshold`, `--smooth`, `--optimizer oc|mma`,
`--stress-limit`, `--overhang +z` (write `--overhang=-z` for negative directions),
`--symmetry AXIS[=POS]` (repeatable), `--material PRESET` (sets E, nu and the yield) / `--yield-strength` (strength verdict),
`--no-trim` (default: clipped to the CAD surface), `--no-drop-debris`, `--fill-cavities`,
`--quiet`. `topop struts` reads a run directory and writes `struts.stl`, `struts.png` and `struts.json` (`--mode layout|skeleton`; `topop struts --help`).
Every command has `--help`. Unless a valid licence key is active, `topop run` and `topop serve`
print one non-commercial notice line on stderr; nothing else changes.

### REST API

`topop serve [--port 8000] [--host 127.0.0.1]` serves the standalone viewer at `/viewer` (and `/`)
and the JSON API under `/api`: meshes, projects, runs, exports (`/api/runs/{id}/result.stl`,
`result.vti`, `result.npz`, `project.json`), plus the viewer's endpoints
(`/api/projects/{id}/entities`, `/selection`, `/viewer-state`, `/api/runs/{id}/progress`). A running
server describes itself at `/docs` and `/openapi.json`. The server answers only requests addressed to localhost
(`TOPOP_ALLOWED_HOSTS` adds names). Projects and runs live in `~/.cache/topop` (`TOPOP_DATA_DIR`),
shared with `topop mcp` and `topop run`.

## Licence keys

Without a key, every feature works; top-op only says it is the non-commercial edition: one stderr
line from `topop run` and `topop serve`, the `about` tool's status, and "non-commercial use" in the
header of every STL file it exports (MCP exports, REST downloads, `topop run` and `topop struts`).
A commercial key removes the notices. Keys are checked offline; nothing is sent anywhere.

```
topop license status [--json]     # noncommercial | valid | expired | not_covered | invalid
topop license activate KEY        # KEY, a file holding it, or - for stdin
topop license deactivate
```

The key is stored in `license.key` in the settings folder (`%APPDATA%\top-op`,
`~/Library/Application Support/top-op` or `~/.config/top-op`); the environment variable
`TOPOP_LICENSE_KEY` overrides it. The Claude Desktop extension and the Claude Code plugin have a
`licence_key` setting that fills that variable; leave it empty to use the stored key. Ask the AI
"what is top-op's licence status?" to have it call `about`. See [PRICING.md](PRICING.md) for plans
and the [user guide](docs/USER_GUIDE.md#licence-key) for details.

## Features

- Voxel SIMP compliance minimization with the **OC** or **MMA** optimizer, density filter and
  Heaviside projection; hex8 finite elements with a geometric-multigrid or banded direct solver.
- **Numbered entities** for talking about the part: surfaces S#, bodies B#, loads L#, supports F#,
  and result regions R# (members with length and thickness, found by skeletonizing the result).
- **Browser viewer** with click-to-select, a live density preview while a run goes, and the
  result coloured by region; opened by `show_model`, also served by `topop serve` at `/viewer`.
- **Loads as you would describe them**: a force (and moment) acting at a point off the part (a
  lever, pole, tyre patch or pin centre) is one load, carried exactly by the selected surface; a
  pure torque; `area` distribution for pressures, `bearing` for a pin in a hole.
- **Multiple load cases**, each with its own forces; supports shared. Compliance and peak stress are
  reported per case.
- **Checks after every run**: separate bodies, floating keep-ins, loads on empty space and sealed
  cavities are reported (`export_stl(fill_cavities=true)` fills the cavities); the stress summary
  also gives the peak away from load and support singularities.
- **Stop rules that end runs**: converged when the density stops changing or when compliance has
  levelled off (objective plateau); OC damps cells that flip-flop.
- **Keep-in / keep-out** reference bodies from any mesh, box / sphere / cylinder zones (`add_zone`),
  and `thicken_region` to lock a result member as solid (optionally grown) or forbid material there
  for the next run.
- **Symmetry planes**: densities mirrored every iteration, so the result is exactly symmetric;
  `voxel_stats` warns when loads, supports or zones (by B#) are not symmetric, and keep-in cells are
  mirrored for the run.
- **Time estimate per set-up** (`voxel_stats` `est_sec_per_iter`, `est_total_s`): counts load cases,
  stress limit, overhang, projection, slender domains and low volume fractions.
- **Stress constraint**: p-norm aggregated von Mises limit with automatic p-continuation
  ([docs/STRESS.md](docs/STRESS.md)); the von Mises field is in every result.
- **Overhang filter** for 3D printing (Langelaar's 45 degree AM filter, any of six build directions).
- **STEP import** (optional extra): surfaces are the exact B-rep faces; holes are cylinders with
  their radius and axis.
- **Selections an agent can describe** for anything no surface covers: face normal, plane, box /
  sphere / cylinder regions.
- **Trim to CAD**: intersect the result with the design mesh so flat faces and hole walls stay exact.
- **Strut generation**: turn a result into an explicit truss of round bars (minimum-volume layout LP
  or the medial axis of the solid), FE-verified against the SIMP result.
- Exports: STL, VTI (density and stress for ParaView), NPZ, re-runnable `project.json` / `run.json`.
- Built-in samples (L-bracket, cantilever, simply supported beam): ask for "the bracket sample".

## Limitations

- Voxel boundaries are stair-stepped: resolution is the only real fix (export smoothing is cosmetic).
  Features thinner than about 2 voxels vanish, and the filter radius sets the smallest member.
- Linear elasticity, one isotropic material. No contact, plasticity, buckling, fatigue, dynamics.
- The stress is a voxel stress: sharp inner corners overshoot, so keep a margin and compare relatively.
  One stress limit per study (not per region or per load case).
- The overhang filter shapes the part; it does not generate support structures.
- CPU only, one run at a time per server process (more runs queue). A memory guard refuses runs
  estimated above half the computer's RAM (at least 2 GB; `TOPOP_MEMORY_CAP_GB` overrides it);
  keep to about 150k active elements on a 16 GB machine.
- Surfaces of a mesh (as opposed to STEP) are recovered from the tessellation; freeform surfaces can
  come out as one large `other` surface. The AI can fall back on a normal, plane or region selection.
- Result regions come from a curve skeleton: they suit beam-like results. Flat walls come out as
  plates; spongy or lattice-like results still split into many short pieces.
- No pin support (radial fixed, tangential free) and no contact: a `bearing` load pushes on half the
  bore wall, and a remote load spreads its moment as if the part were bonded to what loads it.
- L# and F# renumber when one is removed; R# numbers belong to one run.
- No units are enforced or converted: lengths, forces and E just have to be consistent.

## Performance

Per-iteration time (assembly, solve, sensitivities, filter, update) and peak memory, measured on a
shared 4-vCPU x86_64 Linux machine with 15 GB RAM (Python 3.13, OpenBLAS). Timings there scatter by up
to 2x with load; see [docs/PERF.md](docs/PERF.md) for the method and the full tables.

| active elements | grid | s / iteration | setup | peak RSS (float64 / float32) |
|---:|---|---:|---:|---|
| 4 800 | 60x20x4 | 0.14 | 0.1-0.5 s | 0.25 GB |
| 100 000 | 50x50x40 | 1.5 | 5-6 s | 1.3 GB / 1.1 GB |
| 250 880 | 80x56x56 | 3.5-3.8 | 9-15 s | 3.0 GB / 2.5 GB |

A typical study is 40-100 iterations; `voxel_stats` estimates the time of a set-up before it runs
(`est_total_s`). `uv run pytest tests/test_perf.py` re-measures on your machine
and checks the time and memory estimates that `voxel_stats` reports against what it measures.

## Project layout

```
topop/
  cli.py          serve | run | describe | struts | samples | diagnostics | mcp | license
  mcp_server.py   the MCP tools and server instructions
  agent.py        headless Session shared by the CLI and the MCP server
  entities.py     numbered entities S#/B#/L#/F#/R#, label parsing, shared viewer selection
  licensing.py    offline Ed25519 licence keys (soft: notices only, never blocks)
  samples/        built-in sample projects
  core/           pure numpy/scipy, no web imports (contract: problem.py)
                  fem, solver, filters, optimize, mma, voxelize, selection, step, struts, regions, export
  server/         FastAPI app (contract: schemas.py -> OpenAPI)
    viewer/       the built viewer: one self-contained index.html (committed, shipped in the wheel)
    static/       index.html redirecting / to /viewer
web/              viewer source (TypeScript, three.js; REST client), Playwright specs (e2e/)
plugin/           Claude Code plugin (MCP server config, skill); marketplace in .claude-plugin/
packaging/        Claude Desktop extension (.mcpb) manifest, builder and icon
lite/             top-op lite, the in-browser single-page version
tests/            pytest: core, server, CLI, MCP, entities, regions, licensing, validation, perf
examples/         cantilever and bracket (STL, STEP, case files); make_examples.py regenerates them
scripts/          license_tool.py (maintainer: issue keys), validation_report.py
docs/             USER_GUIDE, TROUBLESHOOTING, VALIDATION, LICENSING_OPS, PLAN (design),
                  AGENT (MCP tools), PERF, STRESS
```

## Development

```
make install       uv sync --all-groups and npm ci
make test          full pytest              make test-fast   pytest -m "not slow"
make lint          ruff check + format check + web typecheck
make check         lint + test-fast (run before committing)
make build         the viewer into topop/server/viewer/index.html (commit the result)
make dev           API with reload on :8000 and the Vite dev server
make e2e           Playwright: the viewer against a real server, label unit tests
make static-check  the committed viewer build equals a fresh build
make mcpb          Claude Desktop extension into dist/mcpb/ (validate, pack, smoke test)
make plugin        validate the Claude Code plugin and marketplace (needs the claude CLI)
```

CI (`.github/workflows/ci.yml`) runs lint, the fast tests, the viewer build check and Playwright on
every push and pull request; `slow.yml` runs the slow and perf tests weekly. `extension.yml`
validates the plugin and builds and smoke-tests the `.mcpb` on Linux, macOS and Windows. Pushing a
`v*` tag builds the wheel and sdist, publishes a GitHub release (`release.yml`) and attaches the
`.mcpb` to it.
Conventions (grid ordering, transforms, wire formats) are in [CLAUDE.md](CLAUDE.md); how to contribute
is in [CONTRIBUTING.md](CONTRIBUTING.md); what changed is in [CHANGELOG.md](CHANGELOG.md).

## Citing and acknowledgements

If top-op helps your work, please cite the repository (https://github.com/grint0uc/top-op). It
builds on:

- K. Liu and A. Tovar, "An efficient 3D topology optimization code written in Matlab",
  *Structural and Multidisciplinary Optimization* 50, 1175-1196 (2014) (top3d): the hex8 SIMP
  formulation and the OC update.
- K. Svanberg, "The method of moving asymptotes - a new method for structural optimization",
  *International Journal for Numerical Methods in Engineering* 24, 359-373 (1987): the MMA optimizer.
- M. Langelaar, "An additive manufacturing filter for topology optimization of print-ready designs",
  *Structural and Multidisciplinary Optimization* 55, 871-883 (2017): the overhang filter.

And on numpy, scipy, pyamg, trimesh, manifold3d, scikit-image, FastAPI, the MCP Python SDK,
three.js and OpenCascade (through cadquery-ocp).

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Copyright 2026 Luka Virk.

Free for personal, hobby, research and education use, and for charities, schools and public bodies.
You may modify and share it under the same terms. Any commercial use (selling parts designed with it,
using it at or for a company, offering it as a service, bundling it into a product) needs a commercial
license, from €99/year. See [PRICING.md](PRICING.md) for plans and [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md)
for the terms.

Releases up to and including v0.3.0 were published under MIT and stay MIT for those copies.
Third-party dependencies keep their own licenses.
