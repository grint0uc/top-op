# Changelog

All notable changes to top-op. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may change the case-file
and API format). The release workflow uses the section of the tagged version as the release notes.
0.1.0 and 0.2.0 were not tagged releases; their links point at the last commit of each.

## [Unreleased]

- Claude Code plugin needs no uv or git: `plugin/scripts/topop-mcp.sh` uses uv from PATH or downloads a
  pinned, sha256-checked uv into the plugin's data folder and installs top-op from the GitHub source
  archive into a versioned folder there. Starts run that copy (no uv, no network); a background
  refresh at most once a day switches to a new copy only once it runs. `packaging/smoke_plugin.py`
  and the `plugin launcher` CI job start it on a fresh profile without uv (Linux, macOS, Windows).
- Customer-trial fixes:
  - Loads: `add_load` takes `moment`, a remote `point` (force and moment act there and are carried
    exactly by the selection through an RBE3-like spider: a lever, pole or tyre patch is one load)
    and `distribution` `uniform` | `area` (tributary area: pressures) | `bearing` (pin in a hole:
    the half of the bore the force pushes into, cosine-weighted). Pure torques run. Loads that
    cannot be applied are reported by `add_load` (`"error"`) instead of only at `run`.
  - Stopping: runs also converge on an objective plateau (compliance within 0.1 % over 10 settled
    iterations; the message counts the cells still moving). OC halves the move of cells that
    flip-flop at their move bounds (overhang print front). The stress row is dropped (no adjoint,
    full move) while g < -0.3 and comes back at g > -0.2, before a stop and for the last 5
    iterations. Heaviside beta doubles on a schedule fitted to `max_iter` (beta 64 by ~70 % of it;
    was >= 121 iterations, so no stop rule could fire at the default 100), and MMA's move shrinks
    with beta like OC's; a run too short to finish says "projection unfinished (beta=N of 64)".
  - Results: per-load-case `case_compliance` / `case_stress_max` in every iteration record, `run`
    and `result_stress_summary` (with `cases`); `RunInfo.checks` after every run (separate bodies,
    floating keep-ins, face-only joins, loads/supports on no solid element, sealed cavities) with
    warnings; `export_stl(fill_cavities=true)` and shell counts; `max_excluding_bc` (peak stress
    away from load/support singularities).
  - `voxel_stats`: `est_sec_per_iter` counts load cases, stress, mma, overhang, heaviside,
    slenderness and volfrac, and `est_total_s` gives the whole run (docs/PERF.md). Symmetry planes
    are checked against load cases, supports (F#), the domain and zones (B#), and keep-in cells are
    mirrored for the run. Zone warnings name bodies by `B#`.
  - Regions: keep-in cells are left out (they stay their B#), short stubs merge into nodes,
    symmetric results give mirror twins with equal numbers, flat walls become `plate` regions
    (length x width, outward normal, wall thickness), and `thickness_p10` is reported. Load and
    support glyphs sit on each connected patch (`anchors`) instead of the centroid of all nodes.
  - Case files and `run.json` keep the mesh paths across `load_mesh` + `create_project` and
    restarts.
  - Docs: `add_zone` makes box / sphere / cylinder zones from numbers (README and the user guide
    said it could not); agent docs, tool descriptions and server instructions cover the above.
  - Integration-review fixes: run checks count only load nodes that carry force (the unloaded
    half of a bearing bore no longer reads as "touches no solid") and give the share of the force
    on void; mirrored keep-in cells of a symmetric run are named "B# (mirror image)"; floating
    keep-ins name the loads they carry; overhanging keep-ins are warned about (voxel_stats and
    run checks). `add_load` / `voxel_stats` / L# rows report `n_loaded`, `loaded_bbox`, the
    weighted `centroid` and `moment_at_centroid`, and warn when a bearing force is mostly axial or
    a moment on a bore is carried by axial shear; bearing loads act on the hole axis and their
    glyphs sit on the loaded half. A load on a keep-in face stays on the keep-in. The viewer
    draws moments (curved arrow), remote points (dashed lever) and stays on an explicit `?run=`.
    Not-runnable messages use the project's case numbers and L#/F#. Removed load/support ids are
    never reused. Zones travel with case files and run.json (`topop_meshes/`). `get_run` returns
    outcome, message and wall_s. `export_files(fill_cavities)`, `drop_debris` (default on in the
    MCP export tools), a warning when the untrimmed STL pokes out of the design, `rho_at_max` and
    `max_solid` in `result_stress_summary`, `est_typical_s` in `voxel_stats`, and the plateau stop
    also needs no downward trend (the message tells flip-flopping from drifting cells).

- L-bracket sample makes physical sense: bolted through the two holes next to the wall (was: the whole underside), loaded by a pin in the Ø12 hole (was: a patch of the wall face), with keep-in bolt bosses (Ø14) and pin eye (Ø20); the holes and cable slot stay empty, everything else is design space. With a result shown, keep-in zones draw as outlines only.
- Viewer restyled as a CAD Part Studio: icon toolbar, feature tree on the left (Parts > Surfaces, Bodies, Loads, Supports, Regions; foldable, arrow keys), S#/L#/F#/R# tags beside their entity on leader lines, a selection field and measurements in the status bar, flat load/support glyphs, desaturated blue result regions, an X/Y/Z triad.
- Viewer colours: white page, light-blue part, red loads, dark-blue supports (load/support surfaces are painted), yellow picks, green keep-in, black keep-out; red UI accent; one light theme, no gradients.
- The viewer now opens in your browser (started by `show_model`) instead of inline in the chat.
- Removed the MCP Apps plumbing: the `ui://topop/viewer.html` resource, the viewer-only tools
  `viewer_state`, `set_selection` and `run_progress` (the viewer uses the REST routes), the
  `@modelcontextprotocol/ext-apps` SDK and the "Tell Claude" button. 39 tools.

top-op is now an AI plugin. An AI assistant does every step through the MCP server, and the user
points at numbered entities in a small viewer in the browser. The CAD-style workbench GUI of 0.3.0
is removed. A desktop app (PyInstaller bundles, `topop app`) and GUI additions built after 0.3.0
never shipped in a release and are gone as well.

### Added
- Numbered entities shared by the user and the AI (`topop/entities.py`): surfaces `S#` (facet id + 1,
  deterministic per mesh), bodies `B#` (design and keep-in / keep-out reference bodies), loads `L#`,
  supports `F#` and result regions `R#`. Labels take lists and ranges (`"S3, S5-S7"`); unknown labels
  are errors that list what exists.
- Result regions (`topop/core/regions.py`): the thresholded result is thinned to a curve skeleton and
  split into members (length, mean and minimum thickness), nodes and blobs that partition the solid,
  numbered longest first, with their neighbours.
- Inline viewer: one self-contained HTML file (`topop/server/viewer/index.html`, three.js and the MCP
  Apps SDK inlined, no network requests) served as the MCP App resource `ui://topop/viewer.html` and
  at `topop serve`'s `/viewer`. It draws the numbered entities with labels, keep-in / keep-out zones,
  load arrows and support pins, the result coloured by region and a density view; click or
  shift-click to select, an entity list with keyboard access, light and dark themes, a live density
  preview while a run goes. In MCP Apps hosts it pushes the selection with `ui/update-model-context`
  when offered and sends `ui/message` only on a "Tell Claude" click; standalone it uses the REST API
  and polls for runs and selections the AI makes.
- MCP tools: `show_model` (opens the viewer; its text lists every entity for clients without one),
  `list_entities`, `describe_entity`, `get_selection`, `thicken_region` (locks result regions as a
  keep-in or keep-out body for the next run, optionally grown) and `remove_entities`; viewer-only
  tools (`_meta.ui.visibility: ["app"]`) `viewer_state`, `set_selection` and `run_progress`.
  `add_load` / `add_support` take `target="S3,S5"` and return the new label; `remove_load`,
  `remove_support` and `remove_ref_model` accept `L#`, `F#` and `B#`. `add_zone` makes a box,
  sphere or cylinder keep-in / keep-out zone (a new `B#`) without a mesh file. `describe_mesh` and
  `topop describe` show each facet's `S#` label. 42 tools in all.
- The viewer selection is stored in `<data dir>/selections/<project_id>.json`, shared by `topop mcp`
  and `topop serve`.
- REST: `GET /api/projects/{id}/entities`, `GET|PUT /api/projects/{id}/selection`,
  `GET /api/projects/{id}/viewer-state`, `GET /api/runs/{id}/progress`, `GET /viewer`.
- Claude Desktop extension: `packaging/mcpb/manifest.json` (MCPB manifest 0.4, server type `uv`,
  settings for a licence key and the data folder), built, validated, packed and smoke-tested by
  `make mcpb` (`packaging/build_mcpb.py`) and by the new `extension.yml` workflow on Linux, macOS and
  Windows; `release.yml` attaches the `.mcpb` to the release.
- Claude Code plugin and marketplace: `plugin/` (MCP server via `uvx`, a `licence_key` setting, the
  `topology-optimization` skill) and `.claude-plugin/marketplace.json`; `make plugin` validates both.
- Soft licence keys: `topop license status | activate | deactivate`, checked offline (Ed25519), stored in the
  per-OS settings folder or given in `TOPOP_LICENSE_KEY`. Nothing is ever blocked; without a valid key the
  CLI prints one non-commercial notice line and every STL export (strut STL, MCP, REST, `topop run`,
  `topop struts`) carries the licence status in its header, as do the `license` fields of `run.json` /
  `struts.json`. Diagnostics never include the licensee or licence id. Maintainer tool
  `scripts/license_tool.py` (keygen, issue, verify).
- API: `GET /api/about` (version, release date, licence status, optional update check with
  `TOPOP_UPDATE_CHECK=1`), `POST` / `DELETE /api/license`, `GET /api/diagnostics`; MCP tools `about`
  and `diagnostics`.
- Built-in sample projects (L-bracket, cantilever, simply supported beam) shipped in the package:
  `GET /api/examples`, `POST /api/examples/{id}/project`, MCP tools `list_samples` and `open_sample`.
- CLI `topop diagnostics [--json]` and `topop samples [--json]`; `topop run <sample-id>` runs a built-in
  sample.
- Docs: `docs/USER_GUIDE.md` (the conversation workflow), `docs/TROUBLESHOOTING.md`,
  `docs/VALIDATION.md` (with `tests/test_validation.py` and `scripts/validation_report.py`),
  `docs/LICENSING_OPS.md`.

### Changed
- License changed from MIT to PolyForm Noncommercial 1.0.0: free for non-commercial use, commercial use
  needs a separate license. v0.3.0 and earlier stay MIT.
- Added commercial plans and terms: `PRICING.md` and `COMMERCIAL-LICENSE.md` (draft).
- `web/` now holds only the viewer (TypeScript, three.js, `@modelcontextprotocol/ext-apps`); React,
  zustand and the mock backend are gone. `make build` writes `topop/server/viewer/index.html`, and
  `topop/server/static/index.html` redirects `/` to `/viewer`. `make static-check` compares both.
- The Playwright suite tests the standalone viewer against a real server and the MCP Apps bridge
  inside a fake host page.
- The MCP server instructions describe the label workflow (show the model, let the user point, add
  supports and loads by label, discuss results by region).
- `Session.run` keeps a live density frame per iteration for `run_progress`.
- `cryptography` is a new runtime dependency.
- The development version is now 0.4.0.dev0 (0.3.0 was the last MIT release).
- README and user guide rewritten around installing the plugin and talking to the AI.

### Removed
- The CAD-style workbench GUI from 0.3.0 (ribbon, feature tree, property pages, face picking and
  painting, gizmo primitives, in-browser project files). Everything it did is reachable through the
  MCP tools, except making box / sphere / cylinder keep-in or keep-out zones from numbers, which now
  needs a mesh file.

## [0.3.0] - 2026-11-27

First public release.

### Added
- Strut generation (`topop struts`, MCP `generate_struts`, `POST /api/runs/{id}/struts`): turns a run into an
  explicit truss of round bars with spherical joints, either a minimum-volume layout LP over a ground structure
  (HiGHS, multiple load cases) or the medial axis of the SIMP solid; unioned with keep-in bodies, clipped to the
  design and verified by FE against the SIMP result. The layout LP retries with more candidate bars when the
  capped set is infeasible.
- GUI redesigned as a CAD-style workbench: ribbon with workflow tabs (Model, Boundary Conditions, Domain,
  Optimize, Results), feature tree, property pages, status bar, light and dark themes.
- top-op lite (`lite/`): a single-page in-browser version (STL import, face selection, keep boxes, SIMP in a
  Web Worker, STL export) for trying the method without installing anything.
- Release housekeeping: MIT license, package metadata, contributing guide, issue and PR templates, tag-driven
  release workflow.

### Changed
- Stress constraint is robust at default settings: per-step constraint target with a floor, automatic
  p-continuation from 8 to `stress_pnorm` (now the final exponent, default 64), move caps while the constraint
  is active, a hard volume row, continuation gated on damping.
- Performance: symmetric assembly map (15-17 % lower peak memory), bandwidth ordering by RCM or axis sweep,
  automatic switch from multigrid to the banded solver, calibrated memory and time estimates.

### Fixed
- Validation: supports that leave rigid-body modes free and loads lost to fixed DOFs are rejected; a singular
  stiffness raises instead of returning garbage; input models reject unknown fields and NaN; face ids, angles
  and the load-case index are bounded.
- Core: facets resolved on the raw mesh (non-uniform design scale no longer permutes them), load cases
  renumbered, memory guard checked before voxelizing, inside-out meshes repaired on load, versioned NPZ and
  STEP caches, filter clipping, BLAS threads pinned inside the assembler only.
- Server, CLI and MCP: bounded WebSocket queues, store refresh across processes, upload size cap, host and
  origin checks, queued-run limit, finished runs released from memory, atomic writes; MCP exports require
  absolute paths and never overwrite silently; meaningful CLI exit codes; `describe_mesh(project_id)` reports
  world-space geometry.
- CI stability fixes in the Playwright suite and the history regression test.

## [0.2.0] - 2026-10-08

### Added
- MMA optimizer (`optimizer: "mma"`), alongside OC.
- Symmetry planes: densities mirrored every iteration.
- Von Mises stress recovery and a p-norm aggregated stress constraint (`stress_limit`, `stress_pnorm`);
  `stress_max` per iteration, stress field in the VTI and NPZ exports and `GET /api/runs/{id}/stress`.
- Langelaar 45 degree overhang filter for additive manufacturing, all six build directions.
- STEP import (optional `step` extra): B-rep faces as exact facets with their kind, cached tessellation,
  example `bracket.step`.
- Facets: planar region growing, cylinder detection for holes and fillets (`kind`, `radius`, `axis`), sphere
  detection, `facet_faces` endpoint and MCP tool.
- Trim to CAD: intersect the result with the design mesh (`--trim`, `trim=true`).
- Frontend controls for optimizer, symmetry, stress and overhang; stress colormap; exact facet highlighting;
  design-mesh transform; STEP upload.
- CLI flags `--optimizer`, `--stress-limit`, `--overhang`, `--symmetry`, `--trim`; MCP `set_params` fields and
  `result_stress_summary`.
- GitHub Actions: CI on every push and pull request (lint, fast tests, static-bundle check, Playwright) and a
  weekly slow suite.

### Fixed
- CG breakdown on warm-started solves (Lanczos bound for the Chebyshev smoother, staged fallbacks).
- Overhang base plate is the first active layer, not padding.

## [0.1.0] - 2026-10-08

### Added
- Core: scan-line voxelizer, hex8 FEM with CSR pattern assembly, density filter, Heaviside projection, OC
  optimizer, cantilever benchmark.
- Solver performance: geometric-multigrid PCG, banded Cholesky for small problems, adaptive CG tolerance,
  in-place assembly, memory and time estimates.
- Selections (faces, facets, normal, plane, box, sphere, cylinder) resolved to grid nodes; STL, VTI and NPZ
  export; headless PNG renderer.
- FastAPI server: project, mesh and run store, threaded run manager with WebSocket density streaming, exports
  and previews.
- Three.js frontend: picking, painting, primitives with a gizmo, query selections, density view, project
  import and export; Playwright specs against a mock and the real server.
- Agent interface: headless `Session`, `topop run` and `topop describe`, MCP server, example case files.

[0.3.0]: https://github.com/grint0uc/top-op/releases/tag/v0.3.0
[0.2.0]: https://github.com/grint0uc/top-op/tree/45998e7
[0.1.0]: https://github.com/grint0uc/top-op/tree/eff2cfa
