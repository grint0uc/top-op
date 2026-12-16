# top-op

[![CI](https://github.com/grint0uc/top-op/actions/workflows/ci.yml/badge.svg)](https://github.com/grint0uc/top-op/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial](https://img.shields.io/badge/license-PolyForm%20Noncommercial-orange.svg)](LICENSE)

top-op is a 3D topology optimizer for your own parts. Import an STL (or a STEP file), mark where the
part is held and where it is pushed, say how much material you want to keep, and it removes the rest:
out comes a lighter shape that carries the same loads, as an STL you can print or bring back into CAD.
It uses voxel SIMP (the textbook density method) on the CPU, runs locally with no cloud account, and
has three front ends over the same engine: a browser GUI, a command line for scripted runs, and an MCP
server so Claude can set up and run a study for you.

![Setup: a bracket with a load, a support and a keep-out region](docs/img/gui-setup-light.png)

![Result: optimized bracket over the ghosted design space](docs/img/gui-results-light.png)

![The same result in the dark theme](docs/img/gui-results-dark.png)

## Download the desktop app

For most people this is the way in: no Python, no terminal. Get the file for your system from the
[latest GitHub release](https://github.com/grint0uc/top-op/releases/latest):

| system | file | how to start it |
|---|---|---|
| Windows 10/11, 64-bit | `top-op-<version>-windows-x64.zip` | Unpack the whole zip, then run `top-op\top-op.exe` |
| macOS 11+, Apple silicon | `top-op-<version>-macos-arm64.dmg` | Open the dmg, drag **top-op** to Applications, open it |
| Linux x64 (glibc 2.39+, e.g. Ubuntu 24.04) | `top-op-<version>-linux-x64.tar.gz` | Unpack, run `top-op/top-op` from a terminal |

The app starts the engine on your computer and opens it in its own window; closing the window stops
it. On Linux it opens your web browser instead (Ctrl+C in the terminal stops it). STEP import is
included. The download is large (about 210 MB packed for Linux), mostly because of the CAD kernel
for STEP. Problems on first start: [Troubleshooting](docs/TROUBLESHOOTING.md#starting-top-op).

**First launch of an unsigned build.** Until the builds are code-signed, your system warns you once:

- **macOS** says "top-op cannot be opened because Apple cannot check it for malicious software".
  Right-click **top-op** in Applications and choose **Open**, then **Open** again. Or: System
  Settings > Privacy & Security > **Open Anyway**.
- **Windows** SmartScreen says "Windows protected your PC". Click **More info**, then **Run anyway**.

The desktop builds are new. The macOS and Windows builds come from CI and have not yet been tried on
many machines; there is no Intel-Mac or Windows-on-ARM build. If a release has no file for your
system, or the app does not start, use the [Python install](#power-users-python-install) and please
[open an issue](https://github.com/grint0uc/top-op/issues).

**Privacy:** your parts never leave your computer. No account, no cloud, no telemetry. The engine
listens on 127.0.0.1 only. The one network request: the desktop app asks GitHub whether a newer
release exists (set `TOPOP_UPDATE_CHECK=0` to turn that off).

## Documentation

- [User guide](docs/USER_GUIDE.md): a 10-minute tutorial on a sample, every step and setting in plain
  words, reading results, exporting to CAD and slicers, entering a licence key.
- [Troubleshooting](docs/TROUBLESHOOTING.md): every error message and what to do about it.
- [Validation](docs/VALIDATION.md): how accurate the numbers are, checked against beam theory, the
  classic 88-line SIMP code and independent implementations, with the known limitations.
- [Pricing](PRICING.md) and the [commercial licence terms](COMMERCIAL-LICENSE.md).
- For developers and agents: [AGENT.md](docs/AGENT.md) (Claude/MCP), [STRESS.md](docs/STRESS.md),
  [PERF.md](docs/PERF.md), [PLAN.md](docs/PLAN.md) (design), [packaging/README.md](packaging/README.md)
  (desktop builds), [LICENSING_OPS.md](docs/LICENSING_OPS.md) (issuing keys, maintainer only).

## Try it in your browser

`lite/` holds **top-op lite**, a single-page version that runs entirely in the browser (no install,
no server): STL import, click-to-select faces for supports and loads, keep-in / keep-out boxes, a
SIMP solver in a Web Worker and STL export. It is limited to about 40 000 elements and has none of
the advanced options below. Open it at <https://claude.ai/artifact/52bTh6bZ9fuH14dxokNY3J>.

## Power users: Python install

You need [uv](https://docs.astral.sh/uv/) (it fetches Python 3.12+ by itself). Node is only needed
to rebuild the frontend; the built GUI is committed and ships in the package. The test suite runs on
Linux in CI; macOS and Windows use the same pure-Python package, and only the desktop build is
exercised on them in CI.

As a command-line tool, without cloning (puts `topop` on your PATH):

```
uv tool install "git+https://github.com/grint0uc/top-op"
pipx install "git+https://github.com/grint0uc/top-op"
pip install "git+https://github.com/grint0uc/top-op"          # into an active Python 3.12+ venv
```

From a clone (macOS / Linux; on Windows install uv with
`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`):

```
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/grint0uc/top-op
cd top-op
uv sync
uv run topop serve            # then open http://localhost:8000
```

Optional extras: `step` (STEP import through OpenCascade, about 65 MB), `desktop` (pywebview, a
native window for `topop app`) and `accel` (Embree ray casting). In a clone: `uv sync --extra step`;
with pip: `pip install "topop[step] @ git+https://github.com/grint0uc/top-op"`.

Two ways to start the GUI:

- `topop app`: serves on port 8737 (a free port if that is busy) and opens a window (with the `desktop` extra) or your browser.
- `topop serve [--port 8000]`: serves http://localhost:8000; open it yourself.

## Quick start (GUI)

The first start shows a welcome window with three ready-to-run samples (L-bracket, cantilever,
simply supported beam): click one, then **Run**. The ribbon tabs follow the workflow:

1. **Model**: import an STL, STEP, 3MF, OBJ or PLY file (Import, or drop it on the window), or open
   a sample. Watertight meshes voxelize best.
2. **Boundary Conditions**: select faces (click, shift+click grows a flat face, paint, or a query by
   normal / plane / facet), then add a **Force** (total vector, split over the nodes) or a **Fixture**
   (fixed X/Y/Z). "Preview nodes" shows which grid nodes a selection hits. Fixtures must stop all
   rigid motion.
3. **Domain**: set the resolution (elements along the longest side; start at 30-40) and check the
   element count and the memory and time estimates. Add reference bodies (STL, box, sphere,
   cylinder) as keep-in (forced solid) or keep-out (forced void, for clearances and bolt access).
4. **Optimize**: volume fraction, material preset and unit labels, filter radius, iterations,
   optimizer, symmetry planes, stress limit (or a safety factor on yield), overhang direction; then
   Run. The density updates live; Stop keeps the partial result.
5. **Results**: density or von Mises view, iso threshold and smoothing, then export STL (optionally
   trimmed to the CAD surface), VTI (for ParaView), NPZ, or `project.json` to reload or re-run headless.

The full walkthrough is in the [user guide](docs/USER_GUIDE.md). Projects and runs persist in
`~/.cache/topop` (set `TOPOP_DATA_DIR` to move it).

## Headless CLI

```
uv run topop describe examples/bracket.stl                    # bbox + facet table (planes, cylinders/holes)
uv run topop describe examples/bracket.stl --png bracket.png  # plus a preview render
uv run topop run examples/cantilever.json --max-iter 3 --out out/cantilever   # smoke test, ~2 s
uv run topop run examples/bracket.json --out out/bracket      # 40 iterations, ~17 s on 4 cores
uv run topop run examples/bracket.json --symmetry y --trim --out out/sym   # mirror-symmetric, clipped to the CAD
uv run topop run examples/cantilever.json --stress-limit 0.1 --out out/s   # stress-constrained (MMA)
uv run topop struts out/bracket                               # turn the result into round struts
```

A case file is the project JSON with meshes given as file `path`s; see `examples/bracket.json`
(facet support, normal-query load, keep-out slot) and [examples/README.md](examples/README.md).
`topop run` writes `result.stl`, `result.png`, `result.vti`, `density.npz` and `run.json` (which
re-runs as a case). Exit codes: 0 done, 1 failed, 2 invalid case or arguments, 3 out of memory.
Overrides: `--max-iter`, `--resolution`, `--threshold`, `--smooth`, `--optimizer oc|mma`,
`--stress-limit`, `--overhang +z` (write `--overhang=-z` for negative directions),
`--symmetry AXIS[=POS]` (repeatable), `--trim`, `--quiet`. `topop struts` reads a run directory and
writes `struts.stl`, `struts.png` and `struts.json` (`--mode layout|skeleton`; `topop struts --help`).
Every command has `--help`. Unless a valid licence key is active, `topop run` and `topop serve`
print one non-commercial notice line on stderr; nothing else changes.

## Licence keys

Without a key, every feature works; top-op only says it is the non-commercial edition (a status-bar
badge in the GUI, one stderr line in the CLI, "non-commercial use" in the header of every STL file
it exports: GUI downloads, MCP exports, `topop run` and `topop struts`). A commercial key removes the notices. Keys are checked
offline; nothing is sent anywhere.

```
topop license status [--json]     # noncommercial | valid | expired | not_covered | invalid
topop license activate KEY        # KEY, a file holding it, or - for stdin
topop license deactivate
```

In the GUI: **Help > About top-op and licence**. The key is stored in `license.key` in the settings
folder (`%APPDATA%\top-op`, `~/Library/Application Support/top-op` or `~/.config/top-op`); the
environment variable `TOPOP_LICENSE_KEY` overrides it. See [PRICING.md](PRICING.md) for plans and the
[user guide](docs/USER_GUIDE.md#licence-key) for details.

## Using it from Claude

Claude does not need the GUI: the MCP server runs headless and Claude Code starts it on demand.
No clone needed, `uvx` fetches and runs it straight from GitHub:

```
claude mcp add top-op -- uvx --from git+https://github.com/grint0uc/top-op topop mcp
```

Other setups:

```
claude mcp add top-op -- uv run --directory /path/to/top-op topop mcp     # from a clone
claude mcp add top-op -- topop mcp                                       # after uv tool / pipx install
```

The MCP server exposes 32 tools covering the whole workflow (`load_mesh`, `describe_mesh`,
`create_project`, `add_load`, `add_support`, `add_ref_model`, `set_params`, `voxel_stats`, `run`,
`result_preview`, `export_stl`, `generate_struts`, `open_sample`, `diagnostics`, `about`, ...). Ask something like *"Optimize
examples/bracket.stl: fix the bottom of the plate, push the wall's outer face in +X with 100 N, keep
30 %"* and Claude reads the facet table, picks the faces, smoke-tests and runs. Runs share the data
directory with `topop serve`, so they open in the GUI. Details and pitfalls: [docs/AGENT.md](docs/AGENT.md).

## Features

- Voxel SIMP compliance minimization with the **OC** or **MMA** optimizer, density filter and
  Heaviside projection; hex8 finite elements with a geometric-multigrid or banded direct solver.
- **Multiple load cases**, each with its own forces; supports shared.
- **Keep-in / keep-out** reference bodies (any STL or a box, sphere or cylinder, placed with a gizmo).
- **Symmetry planes**: densities mirrored every iteration, so the result is exactly symmetric.
- **Stress constraint**: p-norm aggregated von Mises limit with automatic p-continuation
  ([docs/STRESS.md](docs/STRESS.md)); the von Mises field is in every result.
- **Overhang filter** for 3D printing (Langelaar's 45 degree AM filter, any of six build directions).
- **STEP import** (optional extra): selections use the exact B-rep faces; holes are cylinder facets
  with their radius and axis.
- **Selections an agent can describe**: facets, face normal, plane, box / sphere / cylinder regions.
- **Trim to CAD**: intersect the result with the design mesh so flat faces and hole walls stay exact.
- **Strut generation**: turn a result into an explicit truss of round bars (minimum-volume layout LP
  or the medial axis of the solid), FE-verified against the SIMP result.
- **Live progress**: density frames and compliance / volume / stress plots stream to the GUI.
- Exports: STL, VTI (density and stress for ParaView), NPZ, re-runnable `project.json` / `run.json`.
- **Desktop app** for Windows, macOS and Linux with built-in sample projects, material presets
  (steel, aluminium, titanium, PLA, PETG, PA12), unit labels and a safety-factor helper.

## Limitations

- Voxel boundaries are stair-stepped: resolution is the only real fix (export smoothing is cosmetic).
  Features thinner than about 2 voxels vanish, and the filter radius sets the smallest member.
- Linear elasticity, one isotropic material. No contact, plasticity, buckling, fatigue, dynamics.
- The stress is a voxel stress: sharp inner corners overshoot, so keep a margin and compare relatively.
  One stress limit per study (not per region or per load case).
- The overhang filter shapes the part; it does not generate support structures.
- CPU only, one run at a time per server (more runs queue). A memory guard refuses runs estimated
  above 6 GB (about 500k active elements); keep to about 150k on a 16 GB machine.
- Facets of a mesh (as opposed to STEP) are recovered from the tessellation; freeform surfaces can
  come out as one large `other` facet. Use a normal, plane or region selection instead.
- No units are enforced or converted: lengths, forces and E just have to be consistent. The GUI's unit
  system only labels fields (the examples are mm with E = 1, so their compliance has no physical unit).
- No undo: **New** and **Delete** act at once. Save `project.json` before experimenting.

## Performance

Per-iteration time (assembly, solve, sensitivities, filter, update) and peak memory, measured on a
shared 4-vCPU x86_64 Linux machine with 15 GB RAM (Python 3.13, OpenBLAS). Timings there scatter by up
to 2x with load; see [docs/PERF.md](docs/PERF.md) for the method and the full tables.

| active elements | grid | s / iteration | setup | peak RSS (float64 / float32) |
|---:|---|---:|---:|---|
| 4 800 | 60x20x4 | 0.14 | 0.1-0.5 s | 0.25 GB |
| 100 000 | 50x50x40 | 1.5 | 5-6 s | 1.3 GB / 1.1 GB |
| 250 880 | 80x56x56 | 3.5-3.8 | 9-15 s | 3.0 GB / 2.5 GB |

A typical study is 40-100 iterations. `uv run pytest tests/test_perf.py` re-measures on your machine
and checks the time and memory estimates shown in the GUI against what it measures.

## Project layout

```
topop/
  cli.py          serve | run | describe | struts | samples | diagnostics | mcp | app | license
  desktop.py      desktop launcher: local server on port 8737 + pywebview window (browser fallback)
  licensing.py    offline Ed25519 licence keys (soft: notices only, never blocks)
  samples/        sample projects served to the GUI's welcome window
  agent.py        headless Session shared by the CLI and the MCP server
  mcp_server.py   MCP tools over the same API
  core/           pure numpy/scipy, no web imports (contract: problem.py)
                  fem, solver, filters, optimize, mma, voxelize, selection, step, struts, export
  server/         FastAPI app (contract: schemas.py -> OpenAPI -> web/src/api/types.gen.ts)
    static/       built frontend, committed and shipped in the wheel
web/              React panels + vanilla Three.js viewport, Playwright specs (e2e/), mock API
lite/             top-op lite, the in-browser single-page version
tests/            pytest: core, server, CLI, MCP, licensing, desktop, validation, perf
examples/         cantilever and bracket (STL, STEP, case files); make_examples.py regenerates them
packaging/        PyInstaller spec, icons, signing scripts for the desktop app
scripts/          license_tool.py (maintainer: issue keys), validation_report.py
docs/             USER_GUIDE, TROUBLESHOOTING, VALIDATION, LICENSING_OPS, PLAN (design),
                  AGENT (Claude/MCP), PERF, STRESS
```

## Development

```
make install       uv sync --all-groups and npm ci
make test          full pytest              make test-fast   pytest -m "not slow"
make lint          ruff check + format check + web typecheck
make check         lint + test-fast (run before committing)
make build         frontend into topop/server/static/ (commit the result)
make dev           API with reload on :8000 and the Vite dev server (proxies /api)
make e2e           Playwright, mock backend and real server
make static-check  the committed topop/server/static equals a fresh build
make types         regenerate web/src/api/types.gen.ts from the API schema
make desktop       desktop bundle for this OS into dist/desktop/ (build, smoke test, archive)
```

CI (`.github/workflows/ci.yml`) runs lint, the fast tests, the static-bundle check and both
Playwright projects on every push and pull request; `slow.yml` runs the slow and perf tests weekly.
`desktop.yml` builds the desktop bundles on macOS, Windows and Linux and smoke-tests them. Pushing a
`v*` tag builds the wheel and sdist, publishes a GitHub release (`release.yml`) and attaches the
desktop bundles to it.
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

And on numpy, scipy, pyamg, trimesh, manifold3d, scikit-image, FastAPI, three.js and OpenCascade
(through cadquery-ocp).

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Copyright 2026 Luka Virk.

Free for personal, hobby, research and education use, and for charities, schools and public bodies.
You may modify and share it under the same terms. Any commercial use (selling parts designed with it,
using it at or for a company, offering it as a service, bundling it into a product) needs a commercial
license, from €99/year. See [PRICING.md](PRICING.md) for plans and [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md)
for the terms.

Releases up to and including v0.3.0 were published under MIT and stay MIT for those copies.
Third-party dependencies keep their own licenses.
